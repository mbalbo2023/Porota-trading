"""Read the sector policy preview from a PAPER gate receipt. No admission authority."""


def _valid_vote(vote, *, native):
    if not isinstance(vote, dict) or type(vote.get("would_block")) is not bool:
        return False
    block = vote["would_block"]
    # Historical sector_concentration may contain only would_block. Native
    # sector always carries a state, including INSUFFICIENT_EVIDENCE.
    if (native or "state" in vote) and vote.get("state") != ("FAIL" if block else "PASS"):
        return False
    if vote.get("evidence_block", False) is not False or vote.get("reason") == "SECTOR_UNMAPPED":
        return False
    if "sector" in vote:
        sector = vote["sector"]
        if not isinstance(sector, str) or sector.strip().upper() in ("", "UNKNOWN", "NO_VERIFICADO"):
            return False
    if "limit" in vote or "open_positions" in vote:
        limit, opened = vote.get("limit"), vote.get("open_positions")
        if (type(limit) is not int or type(opened) is not int or limit < 1 or opened < 0
                or (opened >= limit) != block):
            return False
    # A recorded, nonbinding vote may disagree with execution. A binding vote cannot.
    if "execute_block" in vote:
        executed = vote["execute_block"]
        if type(executed) is not bool or (executed and not block):
            return False
        if "authority" in vote and executed != (block and vote["authority"] == "BINDING"):
            return False
    return True


def sector_would_block(detail):
    """Return one reconciled vote or None. A missing mapping is not a PASS."""
    if not isinstance(detail, dict):
        return None
    claims = {}
    for envelope in ("policy_evaluation", "rc4_policy_evaluation"):
        if envelope not in detail:
            continue
        evaluation = detail[envelope]
        gates = evaluation.get("gates") if isinstance(evaluation, dict) else None
        if not isinstance(gates, dict):
            return None
        for name in ("sector", "sector_concentration"):
            if name not in gates:
                continue
            vote = gates[name]
            if not _valid_vote(vote, native=name == "sector"):
                return None
            for field in ("would_block", "sector", "limit", "open_positions", "authority", "execute_block"):
                if field in vote and claims.setdefault(field, vote[field]) != vote[field]:
                    return None
    return claims.get("would_block")
