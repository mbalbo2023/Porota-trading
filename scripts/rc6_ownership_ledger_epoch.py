"""Bounded, authenticated ownership-ledger rollover; source-only control.

The trusted base must pin a real successor policy. This module has no default
successor, no credentials, and no network capability except an injected GET
function. It returns the complete historic+current comments to the existing
lease/scope validator. Nothing here authorizes deploy or runtime.
"""
from dataclasses import dataclass
import hashlib
import json
import re

REPO_API = "https://api.github.com/repos/mbalbo2023/Porota-trading"
REPO_WEB = "https://github.com/mbalbo2023/Porota-trading"
OWNER = "mbalbo2023"
OWNER_ID = 151845499
ROOT_ISSUE = 980
ROOT_ISSUE_ID = 6216186179
PAGE_SIZE = 100
MAX_COMMENTS = 2500
MAX_EPOCHS = 8
# Advisory early warning before the provider hard cap; authenticated
# protected source change remains the only way to activate a successor.
ROTATION_WARN_AT = 2000
ROTATION_REQUIRED_AT = 2200
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")


def _require(condition, reason):
    if not condition:
        raise ValueError("MAIN_PR_LEDGER_" + reason)


def _positive(value):
    return type(value) is int and value > 0


def _text(value):
    return isinstance(value, str) and bool(value)


def _timestamp(value):
    return isinstance(value, str) and TIMESTAMP.fullmatch(value) is not None


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                    separators=(",", ":")).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class ClosedEpoch:
    number: int
    issue_id: int
    count: int
    sha256: str


@dataclass(frozen=True)
class LedgerPolicy:
    closed: tuple
    active_number: int
    active_issue_id: int

    @classmethod
    def parse(cls, value):
        _require(isinstance(value, dict) and set(value) ==
                 {"schema", "closed", "active_number", "active_issue_id"}
                 and value["schema"] == "rc6.ownership-ledger-epoch.v1",
                 "POLICY_SHAPE")
        rows = value["closed"]
        _require(isinstance(rows, list) and 1 <= len(rows) < MAX_EPOCHS,
                 "EPOCH_BUDGET")
        seals = []
        for row in rows:
            _require(isinstance(row, dict) and set(row) ==
                     {"number", "issue_id", "count", "sha256"}, "SEAL_SHAPE")
            seal = ClosedEpoch(**row)
            _require(_positive(seal.number) and _positive(seal.issue_id)
                     and type(seal.count) is int and 0 <= seal.count <= MAX_COMMENTS
                     and isinstance(seal.sha256, str) and SHA256.fullmatch(seal.sha256),
                     "SEAL_INVALID")
            seals.append(seal)
        policy = cls(tuple(seals), value["active_number"], value["active_issue_id"])
        _require((seals[0].number, seals[0].issue_id) == (ROOT_ISSUE, ROOT_ISSUE_ID)
                 and seals[0].count > 0, "ROOT_IDENTITY")
        _require(_positive(policy.active_number) and _positive(policy.active_issue_id),
                 "ACTIVE_IDENTITY")
        numbers = [row.number for row in seals] + [policy.active_number]
        issue_ids = [row.issue_id for row in seals] + [policy.active_issue_id]
        _require(all(left < right for left, right in zip(numbers, numbers[1:]))
                 and len(set(issue_ids)) == len(issue_ids), "EPOCH_CHAIN")
        return policy


def successor_body(predecessor):
    """Exact opening body of a real successor issue, committed in trusted policy."""
    return "\n".join((
        "RC6 ownership ledger epoch v1",
        f"Predecessor issue: {predecessor.number}",
        f"Predecessor GitHub issue ID: {predecessor.issue_id}",
        f"Predecessor comment census: {predecessor.count}",
        f"Predecessor stable census SHA256: {predecessor.sha256}",
        "Prior decisions remain binding; only exact current-epoch ownership is admitted.",
    ))


def _issue(fetch, number, issue_id, predecessor, active):
    row = fetch(f"/issues/{number}", 256 * 1024)
    _require(isinstance(row, dict) and type(row.get("number")) is int
             and row["number"] == number and type(row.get("id")) is int
             and row["id"] == issue_id
             and row.get("url") == f"{REPO_API}/issues/{number}"
             and row.get("repository_url") == REPO_API
             and row.get("html_url") == f"{REPO_WEB}/issues/{number}"
             and "pull_request" not in row, "ISSUE_IDENTITY")
    user = row.get("user")
    _require(isinstance(user, dict) and user.get("login") == OWNER
             and type(user.get("id")) is int and user["id"] == OWNER_ID
             and row.get("author_association") == "OWNER", "ISSUE_OWNER")
    _require(type(row.get("comments")) is int and 0 <= row["comments"] <= MAX_COMMENTS
             and _timestamp(row.get("created_at")) and _timestamp(row.get("updated_at"))
             and row["created_at"] <= row["updated_at"]
             and row.get("state") in ({"open"} if active else {"open", "closed"}),
             "ISSUE_STATE_OR_COUNT")
    if predecessor is not None:
        _require(row.get("body") == successor_body(predecessor), "ISSUE_ANCESTRY")
    return {key: row[key] for key in ("number", "id", "comments", "created_at",
                                      "updated_at", "state")} | {"body": row.get("body")}


def _comment(row, number):
    _require(isinstance(row, dict) and _positive(row.get("id")), "COMMENT_ID")
    cid = row["id"]
    _require(row.get("issue_url") == f"{REPO_API}/issues/{number}"
             and row.get("html_url") == f"{REPO_WEB}/issues/{number}#issuecomment-{cid}",
             "COMMENT_LOCATION")
    user = row.get("user")
    _require(isinstance(user, dict) and _text(user.get("login")) and _positive(user.get("id"))
             and ((user["login"] == OWNER) == (user["id"] == OWNER_ID)),
             "COMMENT_AUTHOR")
    _require(_text(row.get("node_id")) and _text(row.get("author_association"))
             and _timestamp(row.get("created_at")) and _timestamp(row.get("updated_at"))
             and row["created_at"] <= row["updated_at"]
             and (row.get("body") is None or isinstance(row.get("body"), str)),
             "COMMENT_SHAPE")
    return {key: row.get(key) for key in ("id", "node_id", "html_url", "issue_url",
                 "body", "created_at", "updated_at", "author_association")} | {
                 "user": {"login": user["login"], "id": user["id"]}}


@dataclass(frozen=True)
class EpochCensus:
    number: int
    comments: tuple
    sha256: str

    @property
    def max_comment_id(self):
        return self.comments[-1]["id"] if self.comments else 0


def epoch_census(fetch, number, issue_id, predecessor=None, *, active=False):
    """A bounded complete ordered census; even a short last page has a terminal GET."""
    before = _issue(fetch, number, issue_id, predecessor, active)
    count = before["comments"]
    pages = (count + PAGE_SIZE - 1) // PAGE_SIZE
    items = []
    last = 0
    for page in range(1, pages + 2):
        batch = fetch(f"/issues/{number}/comments?per_page={PAGE_SIZE}&page={page}",
                      6 * 1024 * 1024)
        expected = max(0, min(PAGE_SIZE, count - (page - 1) * PAGE_SIZE))
        _require(isinstance(batch, list) and len(batch) == expected, "PAGINATION_DRIFT")
        for raw in batch:
            row = _comment(raw, number)
            _require(row["id"] > last, "COMMENT_ORDER_OR_DUPLICATE")
            last = row["id"]
            items.append(row)
    _require(len(items) == count, "CENSUS_COUNT")
    _require(before == _issue(fetch, number, issue_id, predecessor, active),
             "ISSUE_SNAPSHOT_DRIFT")
    return EpochCensus(number, tuple(items),
                        _digest({"issue_number": number, "issue_id": issue_id,
                                 "comments": items}))


@dataclass(frozen=True)
class LedgerSnapshot:
    policy: LedgerPolicy
    comments: tuple
    current: EpochCensus

    def rotation_status(self):
        count = len(self.current.comments)
        future_epoch_available = len(self.policy.closed) + 1 < MAX_EPOCHS
        if count >= ROTATION_REQUIRED_AT and not future_epoch_available:
            return "POLICY_CAPACITY_REVIEW_REQUIRED"
        if count >= ROTATION_REQUIRED_AT:
            return "PROTECTED_SUCCESSOR_REQUIRED"
        if count >= ROTATION_WARN_AT:
            return "PLAN_PROTECTED_SUCCESSOR"
        return "BELOW_THRESHOLD"

    def verify_current_receipt(self, receipt):
        row = _comment(receipt, self.current.number)
        _require(row["user"] == {"login": OWNER, "id": OWNER_ID}
                 and row["author_association"] == "OWNER"
                 and sum(row == other for other in self.current.comments) == 1,
                 "CURRENT_RECEIPT_UNVERIFIED")

    def verify_current_unchanged(self, fetch):
        fresh = epoch_census(fetch, self.policy.active_number, self.policy.active_issue_id,
                             self.policy.closed[-1], active=True)
        _require(fresh == self.current, "CURRENT_EPOCH_DRIFT")


def load_ledger(policy_value, fetch):
    """Verify and concatenate all pinned historic ledgers and exactly one current epoch."""
    policy = LedgerPolicy.parse(policy_value)
    historical = []
    predecessor = None
    last = 0
    for seal in policy.closed:
        epoch = epoch_census(fetch, seal.number, seal.issue_id, predecessor)
        _require(len(epoch.comments) == seal.count and epoch.sha256 == seal.sha256,
                 "FROZEN_EPOCH_DRIFT")
        _require(not epoch.comments or epoch.comments[0]["id"] > last,
                 "CROSS_EPOCH_REPLAY")
        historical.extend(epoch.comments)
        last = max(last, epoch.max_comment_id)
        predecessor = seal
    current = epoch_census(fetch, policy.active_number, policy.active_issue_id,
                           predecessor, active=True)
    _require(not current.comments or current.comments[0]["id"] > last, "CROSS_EPOCH_REPLAY")
    return LedgerSnapshot(policy, tuple(historical) + current.comments, current)
