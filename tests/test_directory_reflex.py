"""Exercise both trust boundaries with disposable keys and an isolated Vault."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "matrixos"))
from agents.python_core.directory_reflex import directory_reflex as bridge, exchange
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from core.python_core.mixin.reflex_service import serve_reflex


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.agent = Mock(tree_node={"config":{"reflex_callers":["gold-bridge"]}},
                          path_resolution={"reboot_uuid":"test"}, command_line_args={"universal_id":"health"},
                          _reflex_recent={})
        self.observe = Mock(return_value={"cpu_percent":3})
        self.req = dict(request_id="1"*32, issued_at=int(time.time()), target="health",
                        boot_id="test", operation="system.health")
        self.who = IdentityObject(True, "gold-bridge")

    def send(self, who, **kwargs):
        return serve_reflex(self.agent, dict(self.req, **kwargs), who, "system.health", self.observe)

    def test_only_verified_allowed_hop_can_call_service(self):
        for identity in (None, IdentityObject(False,"gold-bridge"), IdentityObject(True,"other")):
            self.send(identity)
        for extra in (dict(origin="gold-bridge"),dict(boot_id="old"),dict(target="other"),
                      dict(issued_at=0),dict(operation="other")):
            self.send(self.who, **extra)
        self.observe.assert_not_called()
        self.send(self.who)
        self.send(self.who)
        self.observe.assert_called_once()
        self.assertEqual(self.agent.pass_packet.call_args.args[1], "gold-bridge")

    def test_service_default_deny(self):
        self.agent.tree_node = {}
        self.send(self.who)
        self.observe.assert_not_called()

    def test_projection_drops_extra_fields_and_nonfinite_numbers(self):
        for cpu in (float("nan"), 101, True, -1, "secret"):
            self.assertIsNone(bridge.safe_result("system.health",dict(cpu_percent=cpu,memory_percent=1,disk_percent=1)))
        self.assertIsNone(bridge.safe_result("alerts.summary",dict(info=0,warning=0,critical=0,other=0,text="secret")))
        self.assertEqual(bridge.safe_result("directory.check",dict(status="incomplete",reason="IO_FAILURE",path="private")),
                         dict(status="incomplete",reason="IO_FAILURE"))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux mailbox semantics")
class MailboxTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("state","inbox","outbox","progress"):
            (self.root/name).mkdir()
        self.client, self.server = [exchange.Ed25519PrivateKey.generate() for _ in range(2)]
        self.record = dict(pair="lab", client_uid=os.getuid(), client_public=self.client.public_key().public_bytes_raw().hex())
        self.policy = dict(public=self.record,routes={"system.health":"health"},enabled=True)
        self.a = self.make_agent()
        self.req = dict(id="1"*32,pair="lab",job="system.health",issued=int(time.time()))
        self.name = self.req["id"]+".json"

    def make_agent(self):
        a = bridge.Agent.__new__(bridge.Agent)
        a.path_resolution = dict(comm_path_resolved=str(self.root/"progress"), reboot_uuid="test")
        a.command_line_args = dict(universal_id="gold-bridge")
        a.log = Mock()
        a._beacon = Mock()
        a.pass_packet = Mock(return_value=True)
        a._configure(self.policy)
        a._mail = self.root, self.record, self.server
        return a

    def submit(self, key=None, **kwargs):
        raw = exchange.signed(key or self.client,b"request",dict(self.req,**kwargs))
        exchange.publish(self.root/"inbox",self.name,raw)
        self.a.worker()

    def response(self):
        raw = (self.root/"outbox"/self.name).read_bytes()
        return exchange.verified(self.server.public_key().public_bytes_raw().hex(),b"response",raw)

    def test_bad_request_never_dispatched(self):
        self.submit(self.server)
        for extra in (dict(pair="other"),dict(target="health"),dict(job="other"),dict(path="/etc"),
                      dict(handler="fake"),dict(issued=1),dict(issued=int(time.time())+100),dict(id="b"*32)):
            self.submit(**extra)
        self.a.pass_packet.assert_not_called()
        self.assertFalse(list((self.root/"outbox").iterdir()))

    def test_wrong_peer_reply_and_replay_across_restart(self):
        self.submit()
        self.a.pass_packet.assert_called_once()
        data = dict(request_id=self.req["id"],operation="system.health",
                    result=dict(cpu_percent=1,memory_percent=2,disk_percent=3))
        for who in (IdentityObject(False,"health"),IdentityObject(True,"wrong"),None):
            self.a.cmd_reflex_result(data,{},who)
        self.a.cmd_reflex_result(dict(data,operation="alerts.summary"),{},IdentityObject(True,"health"))
        self.assertFalse((self.root/"outbox"/self.name).exists())
        self.a.cmd_reflex_result(data,{},IdentityObject(True,"health"))
        self.assertEqual(self.response()["result"],data["result"])
        self.a = self.make_agent()
        self.submit()
        self.a.pass_packet.assert_not_called()
        self.assertEqual(self.response()["status"],"ok")

    def test_signed_denial_and_tamper(self):
        self.submit(job="alerts.summary")
        self.a.pass_packet.assert_not_called()
        self.assertEqual(self.response()["status"],"denied")
        path = self.root/"outbox"/self.name
        path.write_bytes(path.read_bytes().replace(b"denied",b"ok"))
        with self.assertRaises(exchange.InvalidSignature):
            self.response()

    def test_inbox_rejects_links_fifo_and_oversized(self):
        safe = self.root/"safe"
        safe.write_text("intact")
        path = self.root/"inbox"/self.name
        for create in (lambda: path.symlink_to(safe),lambda: os.link(safe,path),lambda: os.mkfifo(path),
                       lambda: path.write_bytes(b"x"*9000)):
            create()
            self.a.worker()
            self.assertEqual(safe.read_text(),"intact")
            self.assertFalse(path.exists())
        self.a.pass_packet.assert_not_called()

    def test_disabled_and_pair_mismatch(self):
        self.a._policy["enabled"]=False
        self.submit()
        self.a.pass_packet.assert_not_called()
        self.a._policy["enabled"]=True
        self.a._mail=None
        with patch.object(exchange,"open_pair",return_value=(self.root,{},self.server)):
            self.a.worker()
        self.a.pass_packet.assert_not_called()
        self.assertIsNone(self.a._mail)

    def test_timeout_is_not_a_success(self):
        self.submit()
        with patch.object(bridge.time,"monotonic",return_value=time.monotonic()+32):
            self.a.worker()
        self.assertEqual(self.response()["status"],"timeout")

    def test_no_arbitrary_mailbox_paths(self):
        for name in ("../other","/root",".","pair/child","*",None):
            with self.assertRaises(ValueError):
                exchange.location(name)


class RegistryTests(unittest.TestCase):
    def test_encrypted_registry_round_trip_and_deployment_gates(self):
        run = subprocess.run([sys.executable, "-B", "-c", """
import json, secrets, tempfile
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from matrix_gui.modules.vault.crypto.vault_handler import save_vault_singlefile, load_vault_singlefile
from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton, EventBus
from matrix_gui.registry.object_classes import EDITOR_REGISTRY, PROVIDER_REGISTRY
from matrix_gui.swarm_workspace.cls_lib.constraint.constraint_resolver import ConstraintResolver
from matrix_gui.swarm_workspace.cls_lib.deployment.deploy_objects import (
    AgentIR, DeploymentSession, DirectiveCompiler, ManualConstraintFailure)

app=QApplication([])
editor = EDITOR_REGISTRY["reflex_pair"](new_conn=True)
editor.show()
app.processEvents()
public = dict(pair="fixture", client_uid=1001, swarm_uid=1002,
              client_public="1"*64, reflex_public="2"*64)
editor.public.setPlainText(json.dumps(dict(public,private="must never persist")))
assert not editor.is_validated()[0]
editor.public.setPlainText(json.dumps(public))
editor.enabled.setChecked(True)
assert not editor.is_validated()[0]
editor.targets["system.health"].setText("*")
assert not editor.is_validated()[0]
editor.targets["system.health"].setText("worker")
assert editor.is_validated()[0]
entry=editor.serialize()
assert "worker" not in PROVIDER_REGISTRY["reflex_pair"].get_row(entry)
serial=editor.get_serial()
with tempfile.TemporaryDirectory() as tmp:
    path=str(Path(tmp)/"test.vault")
    password=secrets.token_hex(18)
    def write(data,password,vault_path,receipt):
        save_vault_singlefile(data,password,vault_path)
        receipt["saved"]=True
    EventBus.on("vault.update",write)
    VaultCoreSingleton.initialize(dict(registry={}),password,path)
    assert VaultCoreSingleton.get().get_store("registry").set_namespace("reflex_pair",{serial:entry})
    assert b"fixture" not in Path(path).read_bytes()
    restored=load_vault_singlefile(password,path)
    assert restored["registry"]["reflex_pair"][serial]==entry
    VaultCoreSingleton.initialize(restored,password,path)
    resolver=ConstraintResolver()
    assert resolver.is_registry_based("reflex_pair")
    def compile_pair(name="system_health", enabled=True, assigned=True):
        record=resolver.registry.get_namespace("reflex_pair")[serial]
        record["enabled"]=enabled
        tree={"bridge":dict(name="directory_reflex", universal_id="bridge",config={},children=["worker"],
                      constraints=[dict(raw={}, **{"class":"reflex_pair","serial":serial})] if assigned else []),
              "worker":dict(name=name, universal_id="worker",config={},children=[],constraints=[])}
        prepared=DeploymentSession(None,tree,"bridge",resolver)._resolve_constraints_parallel(tree)
        ir={k:AgentIR(k,n,prepared.get(k,{}),n["children"]) for k,n in tree.items()}
        result=DirectiveCompiler(ir,"bridge").compile()["agents"]
        assert "reflex_callers" not in tree["worker"]["config"]
        return result["children"][0]["config"].get("reflex_callers",[])
    # Imported workspace config cannot directly grant access to the new handlers.
    for name in ("system_health", "alert_recorder"):
        raw = dict(name=name, universal_id="worker", config={"reflex_callers":["stale"]}, children=[])
        ir = {"worker": AgentIR("worker",raw,{},[])}
        clean = DirectiveCompiler(ir,"worker").compile()["agents"]
        assert "reflex_callers" not in clean["config"]
        assert raw["config"]["reflex_callers"] == ["stale"]
    assert compile_pair()==["bridge"]
    assert compile_pair(enabled=False)==[]
    for override in (dict(name="alert_recorder"),dict(assigned=False)):
        try:
            compile_pair(**override)
        except ManualConstraintFailure:
            continue
        raise AssertionError("Invalid pairing allowed")
    VaultCoreSingleton.get().close()
"""], cwd=ROOT / "phoenix", env=dict(os.environ,QT_QPA_PLATFORM="offscreen"),
                             capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr.decode()[-1100:])
