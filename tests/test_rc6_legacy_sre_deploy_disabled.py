"""Legacy SRE proposal display is not a second deployment control plane."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import ast
import importlib.util
import json
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load_sre():
    # Exercise the exact module in isolation, without touching runtime/DB or
    # process timezone during a test. The legacy import hook is not authority.
    name = "_rc6_sre_source_regression"
    spec = importlib.util.spec_from_file_location(name, ROOT / "an_sre_deploy.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        name: module,
        "bb_runtime_status": SimpleNamespace(configure_process_timezone=lambda: None),
    }):
        spec.loader.exec_module(module)
    return module


class LegacySreDisabled(TestCase):
    def test_direct_patch_and_rollback_cannot_change_files(self):
        sre = load_sre()
        with TemporaryDirectory() as d:
            root = Path(d)
            proposals = root / "proposals"
            staged = proposals / "proposal-1" / "archivos"
            staged.mkdir(parents=True)
            (staged / "example.py").write_text("new = 2\n")
            live = root / "example.py"
            live.write_text("old = 1\n")
            backups = root / "backups"
            backup = backups / "existing"
            backup.mkdir(parents=True)
            (backup / "example.py").write_text("older = 0\n")
            p = sre.Propuesta("proposal-1", "test", "test", ["example.py"], factible=True)
            with patch.object(sre, "PROPOSALS_DIR", str(proposals)), patch.object(sre, "BACKUP_DIR", str(backups)):
                with self.subTest(action="patch"):
                    result = sre._aplicar_parche(p, str(root))
                    self.assertEqual(live.read_text(), "old = 1\n")
                    self.assertFalse(result)
                live.write_text("old = 1\n")  # reset disposable fixture only
                with self.subTest(action="rollback"):
                    result = sre.revertir("existing", str(root))
                    self.assertEqual(live.read_text(), "old = 1\n")
                    self.assertFalse(result["ok"])
                with self.subTest(action="backup"):
                    with self.assertRaises(RuntimeError):
                        sre.crear_respaldo(p, str(root))
                    self.assertEqual([x.name for x in backups.iterdir()], ["existing"])

    def test_apply_and_enqueue_never_use_alternate_authority(self):
        sre = load_sre()
        p = sre.Propuesta("proposal-1", "test", "test", [], factible=True)
        notify = Mock()
        with TemporaryDirectory() as d, patch.object(sre, "PROPOSALS_DIR", d):
            with patch.object(sre, "condiciones_de_aplicacion", return_value={"puede_aplicar": True, "bloqueos": []}), \
                 patch.object(sre, "autotest", return_value={"ok": True, "detalle":"mock","pasos":[]}) as auto, \
                 patch.object(sre, "crear_respaldo", return_value="id") as backup, \
                 patch.object(sre, "_aplicar_parche", return_value=False) as apply:
                result = sre.aplicar(p, notify, d)
            self.assertFalse(result["ok"])
            auto.assert_not_called()
            backup.assert_not_called()
            apply.assert_not_called()
            queue = sre.encolar_para_confirmacion(p, notify)
            self.assertFalse(queue["ok"])
            self.assertNotIn("codigo", queue)
            self.assertIsNone(sre.validar_confirmacion("any-code"))
            self.assertEqual(list(Path(d).iterdir()), [])
            notify.send.assert_not_called()

    def test_conditions_always_block_even_in_legacy_window(self):
        sre = load_sre()
        with patch.dict(sys.modules, {
            "k_position_manager": SimpleNamespace(get_open_positions=lambda: []),
            "l_order_confirmation": SimpleNamespace(get_pending_proposals=lambda: []),
            "p_risk_guardian": SimpleNamespace(is_halted=lambda: False),
        }):
            result = sre.condiciones_de_aplicacion(datetime(2026, 12, 31, 21))
        self.assertFalse(result["puede_aplicar"])
        self.assertTrue(result["bloqueos"])

    def test_proposal_list_retained_and_authenticated_route_is_fail_closed(self):
        sre = load_sre()
        with TemporaryDirectory() as d:
            folder = Path(d) / "old"
            folder.mkdir()
            row = {"id":"old","titulo":"old","descripcion":"history","archivos_afectados":[],"creada":"2026-12-01"}
            (folder / "propuesta.json").write_text(json.dumps(row))
            with patch.object(sre, "PROPOSALS_DIR", d):
                self.assertEqual(sre.listar(), [row])
            # Execute exact handler body (not another implementation), bypass
            # decorators only to avoid starting the whole legacy web app.
            source = ast.parse((ROOT / "o_dashboard.py").read_text())
            node = next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=="sre_encolar")
            node.decorator_list = []
            env = {"Query":lambda default:default,"Header":lambda default:default,
                   "Optional":__import__("typing").Optional,"_check_auth":Mock()}
            exec(compile(ast.Module(body=[node],type_ignores=[]),str(ROOT / "o_dashboard.py"),"exec"),env)
            fake = SimpleNamespace(listar=Mock(return_value=[row]), Propuesta=sre.Propuesta,
                                   encolar_para_confirmacion=Mock(return_value={"codigo":"dummy"}))
            with patch.dict(sys.modules, {"an_sre_deploy":fake}):
                returned=env["sre_encolar"]("old","test","Bearer test")
            env["_check_auth"].assert_called_once_with("test","Bearer test")
            self.assertFalse(returned["ok"])
            fake.listar.assert_not_called()
            fake.encolar_para_confirmacion.assert_not_called()

    def test_retired_evaluation_and_autotest_never_execute_or_persist(self):
        sre = load_sre()
        p = sre.Propuesta("proposal-1", "test", "test", [], factible=True)
        model = Mock()
        with TemporaryDirectory() as d, patch.object(sre, "PROPOSALS_DIR", d):
            evaluated = sre.evaluar_con_ia(p, model)
            self.assertFalse(evaluated.factible)
            model.consulta_libre.assert_not_called()
            self.assertFalse(sre.autotest(p, d)["ok"])
            with self.assertRaises(RuntimeError):
                sre.guardar(p)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_invalid_or_linked_history_does_not_enter_display(self):
        sre = load_sre()
        with TemporaryDirectory() as d:
            root = Path(d)
            proposals = root / "proposals"
            proposals.mkdir()
            legitimate = proposals / "good"
            legitimate.mkdir()
            (legitimate / "propuesta.json").write_text(json.dumps({"id":"good","creada":"2026-12-01"}))
            corrupt = proposals / "bad"
            corrupt.mkdir()
            (corrupt / "propuesta.json").write_text("[]")
            external = root / "outside"
            external.mkdir()
            (external / "propuesta.json").write_text(json.dumps({"id":"external"}))
            (proposals / "alias").symlink_to(external, target_is_directory=True)
            with patch.object(sre, "PROPOSALS_DIR", str(proposals)):
                self.assertEqual(sre.listar(), [{"id":"good","creada":"2026-12-01"}])
