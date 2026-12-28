"""Read the committed counterfactual closure only; no live calculation or fallback."""
from datetime import datetime, timezone
from rc6_counterfactual_close import read_page, SOURCE


def read_bounded(root=None, *, as_of, offset=0, limit=10, db_path=None, session=None,
                 rules=None, revision=None, filters=None):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("COUNTERFACTUAL_PAGE_BUDGET")
    page = read_page(as_of=as_of, offset=offset, limit=limit, db_path=db_path, root=root,
                     session=session, rules=rules, revision=revision, filters=filters)
    if page is not None:
        return page
    return dict(rows=[], decision_rows=[], counts={}, total=None, decision_total=None,
                source=SOURCE, state="NO_VERIFICADO", reason="SIN_CIERRE_CONTRAFACTICO_VERIFICADO",
                scope="Sólo cierre publicado", close_store=True)


def read(root=None):
    """Compatibility reader, bounded to the same authenticated closure."""
    page = read_bounded(root=root, as_of=datetime.now(timezone.utc))
    return dict(generated_at=page.get("as_of"), source=page["source"], rows=page["rows"],
                counts=page["counts"], available=page["state"] == "HISTORICAL_OBSERVABLE",
                policy="READ_ONLY_NO_DECISION_OR_PARAMETER_CHANGE")
