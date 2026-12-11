from contextlib import closing
from datetime import datetime, timezone
import json

import main
from app.services.phone_jobs import normalize_phone_job,list_phone_jobs
from app.services.polza_video_review import MESSAGE


def test_manual_video_review_stops_ui_polling_without_claiming_failure_or_refund():
    main.init_db()
    settings={"model":"polza:grok-imagine-video-1-5","tokenCost":7,
              "polzaVideoAdmission":{"internal":"must not appear"},
              "polzaVideoScheduleV1":{"manual":True,"state":"unknown_hold"}}
    created=datetime.now(timezone.utc).isoformat()
    job="video_"+"0"*32
    with closing(main.db()) as c,c:
        c.execute("INSERT INTO jobs(id,user_id,mode,provider,status,progress,prompt_original,settings_json,created_at) "
                  "VALUES(?,?,'text_to_video','polza','queued',5,'blue ocean',?,?)",
                  (job,"worker-owner",json.dumps(settings),created))
        c.execute("INSERT INTO token_ledger(id,user_id,delta,reason,meta_json,created_at) VALUES (?,?,?,?,?,?)",
                  ("synthetic-ledger","worker-owner",-7,"generation",json.dumps({"jobId":job}),created))
        row=c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        desktop=main._video_job_payload(row)
        assert desktop["status"]=="queued" and desktop["reviewRequired"] and desktop["error"]==MESSAGE
        assert "polzaVideoAdmission" not in desktop and "polzaVideoScheduleV1" not in desktop
        phone=normalize_phone_job(desktop,modality="video")
        assert phone["status"]=="queued" and phone["terminal"] and phone["reviewRequired"]
        assert phone["message"]==MESSAGE and not phone["billing"]["refunded"]
        assert list_phone_jobs(c,"worker-owner",active_only=True)==[]
        assert list_phone_jobs(c,"worker-owner",active_only=False)[0]["reviewRequired"]
        assert list_phone_jobs(c,"another-user",active_only=False)==[]
        c.execute("UPDATE jobs SET provider='openrouter' WHERE id=?",(job,))
        other=c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        assert "reviewRequired" not in main._video_job_payload(other)
        assert c.execute("SELECT COUNT(*) FROM generation_refunds").fetchone()[0]==0
