import pytest
from app.services.polza_draft_recommendations import (
    parse_recommendations, require_current_recommendations, RecommendationError,
)

ROW = {"upstreamId":"synth/chat","currency":"RUB","group":"text","modelType":"chat",
       "pricingVerified":True,"pricingConditional":False,"quotedUnits":None,
       "inputPerMillionRub":"7.50","outputPerMillionRub":"22.50"}
PAIR = {"modelId":"synth/chat","basisPoints":3877,"supplierIn":"750000000","supplierOut":"2250000000"}
DRAFT = {"modelId":"synth/chat","priceIn":"12.2488976","priceOut":"36.7466928"}


def test_verified_recommendation_rounds_both_directions():
    require_current_recommendations({"rows":[ROW],"lastError":None},[DRAFT],parse_recommendations([PAIR]))


@pytest.mark.parametrize("change",[{"inputPerMillionRub":"7.51"},{"outputPerMillionRub":"22.51"},
                                   {"currency":"USD"},{"pricingVerified":False},{"pricingConditional":True},
                                   {"quotedUnits":[{"unit":"video_per_second"}]},{"group":"audio"}])
def test_changed_or_unknown_supplier_quote_is_stale(change):
    with pytest.raises(RecommendationError, match="POLZA_RECOMMENDATION_STALE"):
        require_current_recommendations({"rows":[{**ROW,**change}],"lastError":None},[DRAFT],[PAIR])


@pytest.mark.parametrize("patch",[{"basisPoints":True},{"basisPoints":10000},{"supplierIn":"1e8"},{"supplierOut":"-1"}])
def test_forged_records_or_prices_do_not_validate(patch):
    with pytest.raises(RecommendationError,match="POLZA_INVALID_RECOMMENDATIONS"):
        parse_recommendations([{**PAIR,**patch}])


def test_forged_price_and_duplicate_recommendations():
    with pytest.raises(RecommendationError,match="POLZA_INVALID_RECOMMENDATIONS"):
        parse_recommendations([PAIR,PAIR])
    with pytest.raises(RecommendationError,match="POLZA_INVALID_RECOMMENDATIONS"):
        require_current_recommendations({"rows":[ROW],"lastError":None},[{**DRAFT,"priceOut":"1"}],[PAIR])


def test_known_zero_is_not_missing():
    row={**ROW,"inputPerMillionRub":"0E-8","outputPerMillionRub":"0"}
    pair={**PAIR,"supplierIn":"0","supplierOut":"0"}
    draft={**DRAFT,"priceIn":"0","priceOut":"0"}
    require_current_recommendations({"rows":[row],"lastError":None},[draft],[pair])
    with pytest.raises(RecommendationError,match="POLZA_RECOMMENDATION_STALE"):
        require_current_recommendations({"rows":[{**row,"inputPerMillionRub":None}]},[draft],[pair])
