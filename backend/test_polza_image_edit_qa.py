"""Synthetic bytes only. Existing production text-to-image is still fenced."""
from base64 import b64decode
import hashlib
import io
import json

from PIL import Image, PngImagePlugin
import pytest

from app.services.polza_image_edit_qa import ClosedEditGrant, SyntheticOwnedUpload, prepare_closed_reference


def _image(fmt="PNG", *, size=(64, 48), image_options=None):
    buf = io.BytesIO()
    with Image.new("RGB", size, (20, 40, 120)) as image:
        image.save(buf, fmt, **(image_options or {}))
    return buf.getvalue()


def _args(**kw):
    return dict(grant=ClosedEditGrant("tester", "mini"), session_user="tester", session_plan="mini",
                upload=SyntheticOwnedUpload("tester", _image()), prompt="Remove the blue background.") | kw


@pytest.mark.parametrize("bad", [
    {"session_user":"other"}, {"session_plan":"admin"}, {"session_plan":"plus"},
    {"grant":ClosedEditGrant("other", "mini")}, {"upload":{"owner_id":"tester", "data":b"bad"}},
    {"upload":SyntheticOwnedUpload("other", b"bad")},
])
def test_wrong_owner_or_plan_refused_before_decode(bad):
    with pytest.raises(PermissionError, match="OWNER_OR_PLAN"):
        prepare_closed_reference(**_args(**bad))


@pytest.mark.parametrize("bad", [
    b"", "https://example.invalid/image.png", b"https://example.invalid/image.png",
    b"\0" * (2 * 1024 * 1024 + 1), _image("GIF"), _image("PNG", size=(2049, 2)),
    _image("PNG", size=(2048, 2048)), _image("JPEG")[:-30],
], ids=['empty', 'url-text', 'url-bytes', 'large-file', 'gif', 'wide', 'many-pixels', 'truncated'])
def test_no_urls_paths_oversized_unsupported_or_truncated_references(bad):
    with pytest.raises(ValueError):
        prepare_closed_reference(**_args(upload=SyntheticOwnedUpload("tester", bad)))


def test_apng_cannot_launder_second_frame():
    buf = io.BytesIO()
    with Image.new("RGB", (16,16), "red") as a, Image.new("RGB", (16,16), "blue") as b:
        a.save(buf, "PNG", save_all=True, append_images=[b], duration=40)
    with pytest.raises(ValueError, match="ANIMATION"):
        prepare_closed_reference(**_args(upload=SyntheticOwnedUpload("tester", buf.getvalue())))


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_canonical_wire_single_reference_and_no_embedded_metadata(fmt):
    exif = Image.Exif()
    exif[274] = 6
    exif[315] = "synthetic-author"
    opt = {"exif": exif, "icc_profile": b"synthetic-icc"}
    if fmt == "PNG":
        meta = PngImagePlugin.PngInfo()
        meta.add_text("Comment", "synthetic-metadata")
        opt["pnginfo"] = meta
    upload = SyntheticOwnedUpload("tester", _image(fmt, image_options=opt))
    proof = prepare_closed_reference(**_args(upload=upload))
    d = json.loads(proof.wire)
    [ref] = d["input"]["images"]
    assert set(d) == {"model", "input", "async"}
    assert d["model"] == "bytedance/seedream-4" and d["async"] is True
    assert d["input"] == {"prompt":"Remove the blue background.", "aspect_ratio":"1:1",
                          "image_resolution":"1K", "images":[ref]}
    assert set(ref) == {"type", "data"} and ref["type"] == "base64"
    assert ref["data"].startswith("data:image/jpeg;base64,")
    jpeg = b64decode(ref["data"].split(",", 1)[1], validate=True)
    with Image.open(io.BytesIO(jpeg)) as checked:
        assert checked.size == (48, 64) and checked.format == "JPEG"
        assert not checked.getexif()
        assert not ({"icc_profile", "comment", "xmp", "exif"} & checked.info.keys())
    assert proof.reference_sha256 == hashlib.sha256(jpeg).hexdigest()
    assert proof.wire_sha256 == hashlib.sha256(proof.wire).hexdigest()
    assert proof.can_submit is False and proof.supplier_quote_rub is None


def test_wire_hash_binds_prompt_and_reference():
    base = prepare_closed_reference(**_args())
    user_edit = prepare_closed_reference(**_args(prompt="Make it warmer."))
    another = SyntheticOwnedUpload("tester", _image(size=(70, 48)))
    image_edit = prepare_closed_reference(**_args(upload=another))
    assert base.reference_sha256 == user_edit.reference_sha256
    assert base.reference_sha256 != image_edit.reference_sha256
    assert len({base.wire_sha256, user_edit.wire_sha256, image_edit.wire_sha256}) == 3


def test_existing_text_to_image_relay_does_not_forward_edit_proof(monkeypatch):
    from test_polza_image_relay import relay, simulate

    proof = prepare_closed_reference(**_args())
    assert len(proof.wire) < relay.MAX_BODY  # Reject contract, not just oversized bytes.
    calls, reply = simulate(monkeypatch, "POST", relay.PATH, body=proof.wire)
    assert calls == [] and reply[0][0] == 400
    accepted, reply = simulate(monkeypatch, "POST", relay.PATH)
    assert len(accepted) == 1 and reply[0][0] == 201
