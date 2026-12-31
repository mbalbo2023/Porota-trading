import unittest
from copy import deepcopy
from scripts import rc6_pre_repair_v2_predecessor as p

def fixture():
    return {"id":p.RUN,"workflow_id":p.WORKFLOW,"run_number":1,"run_attempt":1,"event":"workflow_dispatch",
      "status":"completed","conclusion":"failure","path":p.PATH,"name":p.NAME,"head_sha":p.SOURCE,
      "head_branch":"main",**p.TIMES,"actor":dict(p.ACTOR),"triggering_actor":dict(p.ACTOR),
      "repository":{"id":p.REPO},"head_repository":{"id":p.REPO}}
class StaleAuthority(unittest.TestCase):
    def test_run(self):p.run(fixture())
    def test_negative_run(self):
        for delta in ({"run_attempt":2},{"run_attempt":True},{"run_number":2},{"conclusion":"success"},
            {"actor":{"id":151845499,"login":"other"}},{"head_sha":"0"*40}):
            with self.subTest(delta=delta),self.assertRaises(p.Hold):p.run({**fixture(),**delta})
    def test_listing(self):
        p.listing({"total_count":1,"workflow_runs":[fixture()]})
        for x in (None,{"total_count":True,"workflow_runs":[fixture()]},{"total_count":2,"workflow_runs":[fixture(),fixture()]}):
            with self.subTest(x=x),self.assertRaises(p.Hold):p.listing(x)
    def test_job_step_exact(self):
        doc={"total_count":2,"jobs":deepcopy(p.EXPECTED_JOBS)}
        p.jobs(doc)
        for change in ("missing","false_success","duplicate"):
            bad=deepcopy(doc)
            steps=bad["jobs"][1]["steps"]
            if change=="missing":steps.pop(1)
            elif change=="false_success":steps[1]["conclusion"]="success"
            else:steps.append(dict(steps[1]))
            with self.subTest(change=change),self.assertRaises(p.Hold):p.jobs(bad)
    def test_archive_negative(self):
        for x in (None,b"",b"x"*636):
            with self.assertRaises(p.Hold):p.archive(x)
if __name__=="__main__":unittest.main()
