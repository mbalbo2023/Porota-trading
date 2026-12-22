import unittest
from cadence_probe_next import allowed_role

class ActualRoleTest(unittest.TestCase):
    def test_relative_rootless_commands_with_verified_cwd(self):
        self.assertEqual(allowed_role(["python","bv_paper_runtime.py"],"/app","observer"),
                         "CONTROLLER_SUPERVISOR")
        self.assertEqual(allowed_role(["python","bv_paper_runtime.py","--dynamic-shadow-worker"],"/app","shadow"),"SHADOW")
        self.assertEqual(allowed_role(["python","o_dashboard.py"],"/app","dashboard"),"DASHBOARD")
    def test_reject_relative_wrong_directory_or_role(self):
        for args,cwd,container in (
            (["python","bv_paper_runtime.py"],"/tmp","observer"),
            (["python","bv_paper_runtime.py"],None,"observer"),
            (["python","o_dashboard.py"],"/app","observer"),
            (["python","bv_paper_runtime.py"],"/app","shadow"),
            (["sh","bv_paper_runtime.py"],"/app","observer"),
            (["python","../bv_paper_runtime.py"],"/app","observer"),
        ):
            self.assertEqual(allowed_role(args,cwd,container),"UNKNOWN")
    def test_existing_absolute_child(self):
        self.assertEqual(allowed_role(["python3","/app/bv_paper_runtime.py","--notification-worker"],None,"observer"),"NOTIFICATIONS")

if __name__=="__main__":
    unittest.main()
