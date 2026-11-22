"""Check frozen candidates, persistent activation and rollback through the CLI."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]


class IterationTests(unittest.TestCase):
    def setUp(self):
        official = os.environ.get("O2_OFFICIAL_DIR")
        if not official:
            self.skipTest("Set O2_OFFICIAL_DIR to check iteration artifacts")
        self.official = Path(official).resolve()
        self.protocol = Protocol(self.official)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base = self.root / "baseline"
        self.candidate = self.root / "candidate"
        self.inputs = self.root / "input.jsonl"
        self.feedback = self.root / "feedback.json"
        self.store = self.root / "versions"
        fixtures = PROJECT / "tests/fixtures/contracts/r014"
        self.task = json.loads((fixtures / "cases.json").read_text(encoding="utf-8"))[0]["context"]
        self.inputs.write_text(json.dumps(self.task) + "\n")
        shutil.copytree(fixtures / "assets", self.root / "assets")
        (self.root / "adapters.py").write_text(
            '''
def extract(context, read_material):
    m = context["materials"][0]
    read_material(m["material_id"])
    return dict(schema_version="team-0.2", unit_id=context["audit_unit_id"], execution_status="completed",
                facts=[], evidence=[dict(evidence_id="ev",material_id=m["material_id"],page=m["page_index"],
                evidence_text="Synthetic batch evidence")], missing_materials=[], conflicts=[], warnings=[])

def judge(context, b_result, artifact):
    return dict(schema_version="team-0.2",unit_id=context["audit_unit_id"],execution_status="completed",
                verdict=artifact["config"]["synthetic_label"], applicability="applicable",
                reason_code="synthetic",reason="Synthetic policy decision",evidence_refs=["ev"],hit_rules=[],rule_results=[])

def annotate(context,target,read_material):
    read_material(target["material_id"])
    return dict(value="Synthetic target",status="value",bbox=[0.1,0.2,0.8,0.4])

def decide(feedback, tasks, artifacts):
    key=("R014","3.0")
    config=dict(artifacts[key]["config"],synthetic_label="reject")
    return dict(decisions=[dict(packet_id=p["packet_id"],decision="accept",reason="Synthetic reviewed fix",
                rule_citations=[dict(rule_id="R014",rule_version="3.0",quote=artifacts[key]["rule"]["rule_text"])])
                for p in feedback["items"]],
                updates=[dict(rule_id="R014",rule_version="3.0",config=config,
                         packet_ids=[p["packet_id"] for p in feedback["items"]])])
''', encoding="utf-8",
        )

    def cli(self, *args, ok=True):
        env = dict(os.environ, O2_OFFICIAL_DIR=str(self.official), PYTHONPATH=str(self.root))
        run = subprocess.run([sys.executable, "-B", str(PROJECT / "app.py"), *map(str,args)],
                             cwd=self.root, env=env, capture_output=True, text=True, encoding="utf-8",timeout=30)
        if ok:
            self.assertEqual(run.returncode, 0, run.stderr)
        else:
            self.assertNotEqual(run.returncode, 0)
        return run

    def build(self, decider=True):
        config=dict(mode="team",extractor="adapters:extract",judge="adapters:judge",
                    annotator="adapters:annotate",synthetic_label="pass")
        if decider:
            config["iteration_decider"]="adapters:decide"
        (self.root / "config.json").write_text(json.dumps(config))
        rules=[dict(rule_id=rid,version="3.0",rule_text=f"Synthetic frozen rule {rid}") for rid in ("R014","R001")]
        (self.root / "rules.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rules))
        self.cli("build","--rules",self.root/"rules.jsonl","--config",self.root/"config.json","--out",self.base)
        self.base_digest=self.protocol.path_digest(self.base)
        self.packet=dict(schema_version="1.3.1",feedback_id="synthetic",base_artifact_sha256=self.base_digest,
                         items=[dict(packet_id="p1",audit_unit_id=self.task["audit_unit_id"],
                                     teacher_proposal="Synthetic reviewed suggestion",teacher_source="synthetic_teacher")])
        self.feedback.write_text(json.dumps(self.packet))

    def iterate(self, ok=True):
        return self.cli("iterate","--base",self.base,"--feedback",self.feedback,"--input",self.inputs,
                        "--out",self.candidate,ok=ok)

    def test_changed_candidate_reuses_unaffected_artifact_and_preserves_baseline(self):
        self.build()
        self.iterate()
        report=json.loads((self.candidate/"iteration_report.json").read_text())
        self.assertEqual(report["action"],"changed")
        self.assertEqual(report["decisions"][0]["teacher_source"],"synthetic_teacher")
        old=json.loads((self.base/"artifact_manifest.json").read_text())["entries"]
        new=json.loads((self.candidate/"artifact_manifest.json").read_text())["entries"]
        self.assertEqual(old[0],new[0])
        self.assertNotEqual(old[1]["sha256"],new[1]["sha256"])
        self.assertEqual(self.protocol.path_digest(self.base),self.base_digest)
        self.assertEqual(report["base_artifact_sha256"],self.base_digest)
        self.iterate(ok=False)
        self.assertEqual(self.protocol.path_digest(self.base),self.base_digest)

    def test_no_decider_defers_and_keeps_executable_policy_hashes(self):
        self.build(decider=False)
        self.iterate()
        report=json.loads((self.candidate/"iteration_report.json").read_text())
        self.assertEqual((report["action"],report["decisions"][0]["decision"]),("no_change","defer"))
        self.assertEqual((self.base/"artifact_manifest.json").read_bytes(),
                         (self.candidate/"artifact_manifest.json").read_bytes())
        self.assertEqual(self.protocol.path_digest(self.base),self.base_digest)

    def test_bad_hash_duplicate_packet_and_unbound_input_leave_no_candidate(self):
        self.build()
        for mutation in ("hash","duplicate","unknown"):
            with self.subTest(mutation=mutation):
                packet=json.loads(json.dumps(self.packet))
                if mutation=="hash":
                    packet["base_artifact_sha256"]="0"*64
                elif mutation=="duplicate":
                    packet["items"]*=2
                else:
                    packet["items"][0]["audit_unit_id"]="unknown"
                self.feedback.write_text(json.dumps(packet))
                self.iterate(ok=False)
                self.assertFalse(self.candidate.exists())
        self.assertEqual(self.protocol.path_digest(self.base),self.base_digest)

    def test_unreviewed_or_untraceable_changes_are_rejected(self):
        self.build()
        module = self.root / "adapters.py"
        original = module.read_text()
        for replacement in ("unrelated quote", "reject"):
            with self.subTest(replacement=replacement):
                if replacement == "unrelated quote":
                    edited = original.replace('quote=artifacts[key]["rule"]["rule_text"]', 'quote="unrelated quote"')
                else:
                    edited = original.replace('decision="accept"', 'decision="reject"')
                module.write_text(edited)
                self.iterate(ok=False)
                self.assertFalse(self.candidate.exists())
        self.assertEqual(self.protocol.path_digest(self.base), self.base_digest)

    def test_versions_survive_restart_and_infer_and_annotate_follow_active_hash(self):
        self.build()
        self.iterate()
        registered=[]
        for artifact in (self.base,self.candidate,self.base):
            result=self.cli("version","--store",self.store,"register","--artifacts",artifact)
            registered.append(json.loads(result.stdout)["sha256"])
        self.assertEqual(registered[0],registered[2])
        baseline,candidate=registered[:2]

        def select(action,sha,previous=None):
            args=["version","--store",self.store,action,"--sha256",sha]
            if previous:
                args.extend(["--expected-active",previous])
            self.cli(*args)

        def predict(name):
            out=self.root/f"{name}.jsonl"
            self.cli("infer","--input",self.inputs,"--artifacts",self.store,"--out",out)
            return json.loads(out.read_text())

        select("activate",baseline)
        self.assertEqual(predict("baseline")["label"],"pass")
        select("activate",candidate,baseline)
        self.assertEqual(predict("candidate")["label"],"reject")
        target=dict(annotation_id="a1",audit_unit_id=self.task["audit_unit_id"],
                    material_id=self.task["materials"][0]["material_id"],page_index=1,target="Synthetic target",
                    value_type="string_or_null",normalization="unicode_nfkc_strip",bbox_format="normalized_xyxy")
        targets=self.root/"targets.jsonl"
        targets.write_text(json.dumps(target)+"\n")
        out=self.root/"annotations.jsonl"
        self.cli("annotate","--input",self.inputs,"--targets",targets,"--artifacts",self.store,"--out",out)
        self.assertEqual(json.loads(out.read_text())["label"],"reject")
        self.cli("version","--store",self.store,"rollback","--sha256",baseline,"--expected-active",baseline,ok=False)
        select("rollback",baseline,candidate)
        self.assertEqual(predict("rollback")["label"],"pass")
        state=json.loads(self.cli("version","--store",self.store,"list").stdout)
        self.assertEqual(state["active_sha256"],baseline)
        self.assertEqual(len(state["versions"]),2)
        self.assertEqual([row["action"] for row in state["history"]],["activate","activate","rollback"])
        manifest=self.store/"artifacts"/baseline/"artifact_manifest.json"
        manifest.write_bytes(manifest.read_bytes()+b" ")
        self.cli("infer","--input",self.inputs,"--artifacts",self.store,"--out",self.root/"tampered.jsonl",ok=False)
        self.assertFalse((self.root/"tampered.jsonl").exists())


if __name__=="__main__":
    unittest.main()
