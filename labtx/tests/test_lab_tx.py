"""Regression tests for LabTX ownership, preview and startup rollback."""

from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import subprocess
from threading import RLock
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from labtx import __main__ as lab
from labtx.device import probe_device

from apps.lab_tx import radio_tx_dashboard as web

INFO_URI = "ip:192.168.1.101"
JAM_URI = "ip:192.168.1.102"
RX_URI = "ip:192.168.1.11"
DEVICES = dict(zip(lab.ROLES, (INFO_URI, JAM_URI)))


class VerifyDevicesTest(unittest.TestCase):
    def test_empty_serial_falls_back_to_neighbour_mac(self):
        with patch("labtx.device.subprocess.run", side_effect=[
            SimpleNamespace(stdout="\thw_serial: \n\tfw_version: v0.39-dirty\n"),
            SimpleNamespace(stdout="192.168.1.101 dev enp4s0 lladdr 02:11:22:33:44:01 REACHABLE\n"),
        ]):
            self.assertEqual(probe_device(INFO_URI), "mac:02:11:22:33:44:01")

    def test_same_board_different_address_is_refused(self):
        probe = Mock(side_effect=lambda uri, **_: "serial:duplicate")
        with self.assertRaisesRegex(RuntimeError, "独立序列号"):
            lab.verify_devices(DEVICES, DEVICES, RX_URI, probe=probe)

    def test_second_wave_cannot_alias_already_running_wave(self):
        with self.assertRaisesRegex(ValueError, "相同的物理设备"):
            lab.verify_devices(
                DEVICES, {"interference_tx": JAM_URI}, RX_URI,
                probe=Mock(return_value="serial:existing"),
                known_roles={"broadcast_tx": "serial:existing"},
            )

    def test_exact_and_alias_rx_addresses_are_rejected(self):
        configured = {**DEVICES, "broadcast_tx": RX_URI}
        probe = Mock(return_value="serial:receiver")
        with self.assertRaisesRegex(ValueError, "接收地址"):
            lab.verify_devices(configured, {"broadcast_tx": RX_URI}, RX_URI, probe=probe)
        probe.assert_not_called()
        with self.assertRaisesRegex(ValueError, "同一台硬件"):
            lab.verify_devices(DEVICES, {"broadcast_tx": INFO_URI}, RX_URI, probe=probe)

    def test_selected_uris_are_pinned_to_roles(self):
        probe = Mock()
        with self.assertRaisesRegex(ValueError, "配置不一致"):
            lab.verify_devices(DEVICES, {"broadcast_tx": JAM_URI}, RX_URI, probe=probe)
        probe.assert_not_called()

    def test_distinct_devices_can_be_selected(self):
        probe = Mock(side_effect=lambda uri, **_: f"serial:{uri}")
        self.assertEqual(
            lab.verify_devices(DEVICES, DEVICES, RX_URI, probe=probe),
            {"broadcast_tx": f"serial:{INFO_URI}", "interference_tx": f"serial:{JAM_URI}"},
        )


class PreviewTest(unittest.TestCase):
    def test_preview_blocks_decoded_paths_with_queries(self):
        with TemporaryDirectory(dir=lab.PACKAGE.parent) as directory:
            config_path = Path(directory) / "lab_tx.yaml"
            config_path.write_text(
                (lab.PACKAGE / "config.yaml").read_text(encoding="utf-8").replace(
                    "~/.local/state/rm-sdr/labtx", Path(directory).as_posix()
                ),
                encoding="utf-8",
            )
            delegated_get = Mock()
            delegated_post = Mock()
            acquire_server = MagicMock()
            hardware = Mock()
            transmit = MagicMock()

            def fake_server(_address, handler_cls):
                def run():
                    for method, path in (
                        ("GET", "/api/%63heck-sdr?detail=1"),
                        ("GET", "/api/check-four-sdr?detail=1"),
                        ("GET", "/api/tx-hardware-%73tatus?force=yes"),
                        ("POST", "/api/start-dual-tx?force=yes"),
                        ("POST", "/api/%63heck-sdr?force=yes"),
                        ("POST", "/api/tx-wave-stop?wave=broadcast"),
                    ):
                        with self.subTest(method=method, path=path):
                            handler = object.__new__(handler_cls)
                            handler.path = path
                            handler._send_json = Mock()
                            getattr(handler, "do_" + method)()
                            handler._send_json.assert_called_once()

                acquire_server.__enter__.return_value.serve_forever.side_effect = run
                return acquire_server

            with ExitStack() as stack:
                for target, name, replacement in (
                    (web, "RadioTxHttpServer", fake_server),
                    (web.RadioTxHandler, "do_GET", delegated_get),
                    (web.RadioTxHandler, "do_POST", delegated_post),
                    (web, "GENERATED_ROOT", web.GENERATED_ROOT),
                    (lab, "probe_device", hardware),
                    (lab, "TxLeases", transmit),
                    (lab.signal, "signal", Mock()),
                    (lab.sys, "stdout", io.StringIO()),
                ):
                    stack.enter_context(patch.object(target, name, replacement))
                stack.enter_context(patch.dict(os.environ, {}, clear=False))
                self.assertEqual(lab.main(["--preview", "--port", "0", "--config", str(config_path)]), 0)
            self.assertTrue(acquire_server.__enter__.return_value.serve_forever.called)
            delegated_get.assert_not_called()
            delegated_post.assert_not_called()
            hardware.assert_not_called()
            transmit.return_value.__enter__.return_value.acquire.assert_not_called()


class LauncherProcessGuardTest(unittest.TestCase):
    @unittest.skipUnless(Path("/opt/ros/humble/setup.bash").is_file(), "requires the ROS 2 Humble launcher environment")
    def test_detects_session_worker_without_matching_own_helper_shell(self):
        with TemporaryDirectory() as directory:
            launcher = Path(directory) / "start_dual_tx.sh"
            launcher.write_text(
                'source "$1"\nrm_radio_residual_pids start_dual_tx.sh rm_interference_tx_node\n',
                encoding="utf-8",
            )
            env = dict(os.environ, RMSDR_LABTX_SESSION=Path(directory).name,
                       LAB_TX_CONFIG=str(lab.PACKAGE / "config.yaml"))
            worker = subprocess.Popen(["bash", "-c", "exec -a rm_interference_tx_node sleep 10"], env=env)
            try:
                result = subprocess.run(
                    ["bash", str(launcher), str(lab.VENDOR / "apps/lab_tx/env.sh")],
                    env=env, capture_output=True, text=True, check=True, timeout=5,
                )
                self.assertEqual(result.stdout.split(), [str(worker.pid)])
            finally:
                worker.terminate()
                worker.wait(timeout=3)


class PinyTxProfileTest(unittest.TestCase):
    def test_dual_plans_keep_nominal_centers_and_use_piny_hardware_settings(self):
        for side, lo_hz, sign in (("red", 433_600_000, -1), ("blue", 433_520_000, 1)):
            for level, (jam_offset_hz, bandwidth_hz) in enumerate(
                ((1_400_000, 940_000), (1_100_000, 860_000), (800_000, 250_000)), start=1
            ):
                with self.subTest(side=side, level=level):
                    state = web.default_state()
                    state.update(side=side, level=level)
                    for device in state["four_sdr"].values():
                        device["sample_rate"] = 1_000_000
                    pair = web.build_dual_plans(state)
                    for wave, offset_hz, bw_hz in (
                        ("broadcast", sign * 400_000, 540_000),
                        ("interference", sign * jam_offset_hz, bandwidth_hz),
                    ):
                        plan = pair[wave]
                        rf = plan["rf"]
                        self.assertEqual(rf["tx_lo_hz"], lo_hz)
                        self.assertEqual(rf["tx_rf_bandwidth_hz"], 4_000_000)
                        self.assertEqual(rf["baseband_offset_hz"], offset_hz)
                        self.assertEqual(rf["center_hz"], lo_hz + offset_hz)
                        self.assertEqual(rf["bandwidth_hz"], bw_hz)
                        self.assertEqual(plan["modulation"]["sample_rate"], 4_000_000)
                        self.assertEqual(plan["modulation"]["sps"], 188)
                        args, setters = web._generated_tx_ros_args(plan, DEVICES[f"{wave}_tx"])
                        self.assertIn("sample_rate:=4000000.0", args)
                        self.assertEqual(json.loads(setters)["center_f"], lo_hz + offset_hz)
                        self.assertEqual(json.loads(setters)["BW_ganrao"], bw_hz)

    def test_iio_preinit_uses_lo_and_full_hardware_bandwidth(self):
        state = web.default_state()
        state.update(side="blue", wave="interference", level=3)
        device = {"uri": JAM_URI, "rf_port": "A", "sample_rate": 1_000_000, "attenuation_db": 60}
        state["tx"].update(device)
        plan = web.build_plan(state)
        completed = SimpleNamespace(returncode=0, stdout="", stderr="")
        with (
            patch.dict(os.environ, {"RM_RADIO_IIO_PREINIT": "true"}),
            patch.object(web.subprocess, "run", return_value=completed) as run,
        ):
            web._preinit_tx(plan, state)
            web._preinit_role_tx(plan, device)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertIn(f"init_ad9361_tx {JAM_URI} 433520000 4000000 60.0 A 4000000 strict", call.args[0][-1])


class DualStartTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(TemporaryDirectory(dir=lab.PACKAGE.parent))
        self.stack.enter_context(patch.dict(os.environ, {
            "BROADCAST_TX_URI": INFO_URI, "INTERFERENCE_TX_URI": JAM_URI,
            "BROADCAST_TX_ATTENUATION_DB": "61", "INTERFERENCE_TX_ATTEND_GR": "63",
        }))
        self.stack.enter_context(patch.object(web, "LOG_ROOT", Path(directory)))
        self.stack.enter_context(patch.object(web, "_assert_tx_start_allowed"))
        self.state = web.default_state()
        self.state["tx"]["lab_confirm"] = True
        self.server = SimpleNamespace(
            tx_lock=RLock(),
            dual_tx_process=None,
            authorize_devices=Mock(return_value=(42, 43)),
            lab_tx_effective_confirm=Mock(return_value=True),
        )

    def test_partial_preinitialization_mutes_both_devices(self):
        cleanup = Mock(return_value={"requested_pids": []})
        mute = Mock(return_value={"ok": False, "required": True})
        with (
            patch.object(web, "_preinit_role_tx", side_effect=[{}, RuntimeError("device offline")]),
            patch.object(web, "_cleanup_failed_tx_start", cleanup),
            patch.object(web, "_mute_and_verify_tx_hardware", mute),
        ):
            with self.assertRaises(web.TxSafetyError) as caught:
                web.start_dual_tx(self.server, self.state)
        self.server.authorize_devices.assert_called_once_with(DEVICES)
        cleanup.assert_called_once_with(None, [])
        mute.assert_called_once_with([INFO_URI, JAM_URI])
        self.assertFalse(caught.exception.safety["hardware_mute"]["ok"])
        self.assertIsNone(self.server.dual_tx_process)

    def test_pair_uses_independent_settings_and_inherited_leases(self):
        proc = Mock(pid=100)
        with (
            patch.object(web, "_preinit_role_tx", return_value={}) as prepare,
            patch.object(web, "_verify_dual_managed_process_start") as verify,
            patch.object(web, "_require_tx_node_started", return_value={}),
            patch.object(web.subprocess, "Popen", return_value=proc) as launch,
        ):
            result = web.start_dual_tx(self.server, self.state)
        self.assertTrue(result["已启动"])
        self.assertEqual(verify.call_count, 2)
        self.assertIs(self.server.dual_tx_process, proc)
        self.assertEqual(launch.call_args.kwargs["pass_fds"], (42, 43))
        self.assertEqual(
            [(call.args[1]["uri"], call.args[1]["attenuation_db"]) for call in prepare.call_args_list],
            [(INFO_URI, 61.0), (JAM_URI, 63.0)],
        )


class WorkerExitTest(unittest.TestCase):
    def test_late_dual_exit_invokes_cleanup_and_reports_unverified_mute(self):
        server = SimpleNamespace(
            dual_tx_process=Mock(), tx_process=None,
            wave_processes={"broadcast": None, "interference": None},
        )
        server.dual_tx_process.poll.return_value = 3
        mute = {"ok": False, "required": True}
        with patch.object(web, "stop_dual_tx", return_value={"hardware_mute": mute}) as stop:
            web.reap_exited_transmitters(server)
        stop.assert_called_once_with(server)
        self.assertEqual(server.last_mute, mute)


if __name__ == "__main__":
    unittest.main()

