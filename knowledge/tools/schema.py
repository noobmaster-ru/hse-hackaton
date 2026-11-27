"""Generate the v1 JSON Schema files from shared field definitions."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = {"type": "string"}
NONEMPTY = {"type": "string", "minLength": 1}
OPTIONAL = {"type": ["string", "null"]}
COUNT = {"type": "integer", "minimum": 0}
DIGEST = {"type": ["string", "null"], "pattern": "^[a-f0-9]{64}$"}
EVIDENCE = ["source_confirmed", "locally_reproduced", "verdict_only", "hypothesis", "unverified", "conflicting"]


def array(items, minimum=0):
    return {"type": "array", "items": items, "minItems": minimum}


def obj(**fields):
    return {"type": "object", "required": list(fields), "properties": fields}


def ids(prefix):
    return {"type": "string", "pattern": "^" + prefix + "-[A-Za-z0-9._-]+$"}


STRINGS = array(NONEMPTY)
PROBLEM = obj(canonical_id=NONEMPTY,title=OPTIONAL,summary=OPTIONAL,tags=STRINGS,
              constraints=STRINGS,input_structure=OPTIONAL,output_semantics=OPTIONAL,statement_artifact=OPTIONAL)
SUBMISSION = obj(id=OPTIONAL,language=OPTIONAL,verdict=OPTIONAL,sha256=DIGEST,source_artifact=OPTIONAL)
REFERENCE = obj(relation={"enum":["missing","same_submission_fix","same_problem_accepted","independent_reference"]},
                verdict=OPTIONAL,sha256=DIGEST,source_artifact=OPTIONAL)
BUG = obj(summary=OPTIONAL,wrong_assumption=OPTIONAL,mechanism=OPTIONAL,
          wrong_code_excerpt=OPTIONAL,correct_code_excerpt=OPTIONAL,
          root_cause_status={"enum":["unknown","hypothesis","supported","demonstrated"]},generalization=OPTIONAL)
TEST = obj(stdin=OPTIONAL,expected_stdout=OPTIONAL,actual_stdout=OPTIONAL,
           failure_mode=NONEMPTY,input_validity_status=NONEMPTY,comparison_method=NONEMPTY,
           verification_status=NONEMPTY,evidence_refs=array(NONEMPTY,1))
PROVENANCE = obj(source_id={"enum":["trickybugs","codehacks","openr1"]},record_locator=NONEMPTY,license_status=NONEMPTY)
VERSION = {"const":1}
CASE = obj(schema_version=VERSION,id=ids("C"),problem=PROBLEM,submission=SUBMISSION,reference=REFERENCE,
           bug=BUG,counterexamples=array(TEST),pattern_ids=array(ids("P")),recipe_ids=array(ids("R")),
           evidence_status={"enum":EVIDENCE},provenance=array(PROVENANCE,1))
PATTERN = obj(schema_version=VERSION,id=ids("P"),name=NONEMPTY,category=NONEMPTY,algorithm_tags=STRINGS,
              problem_tags=STRINGS,data_structure_tags=STRINGS,aliases=STRINGS,description=NONEMPTY,
              wrong_assumption=NONEMPTY,code_signals=array(NONEMPTY,1),preconditions=array(NONEMPTY,1),
              trigger_conditions=array(NONEMPTY,1),non_applicable_when=array(NONEMPTY,1),failure_modes=STRINGS,
              attack_summary=NONEMPTY,case_ids=array(ids("C"),1),recipe_ids=array(ids("R"),1),
              support=obj(case_count=COUNT,verified_case_count=COUNT),knowledge_status=NONEMPTY)
RECIPE = obj(schema_version=VERSION,id=ids("R"),name=NONEMPTY,pattern_ids=array(ids("P"),1),
             case_ids=array(ids("C"),1),input_structure_tags=STRINGS,preconditions=array(NONEMPTY,1),
             parameters=array(obj(name=NONEMPTY,description=NONEMPTY,suggested_values={"type":"array"})),
             construction_steps=array(NONEMPTY,1),validity_constraints=array(NONEMPTY,1),variants=STRINGS,
             non_applicable_when=array(NONEMPTY,1),expected_effect=NONEMPTY,verification_hint=NONEMPTY,
             pseudocode=OPTIONAL,knowledge_status=NONEMPTY)
MANIFEST = obj(schema_version=VERSION,build_id=NONEMPTY,status={"const":"research_only"},
               counts=obj(cases=COUNT,patterns=COUNT,recipes=COUNT,problems=COUNT,verified_cases=COUNT),
               files={"type":"object"},split=NONEMPTY,scope=NONEMPTY)
SCHEMAS = {"case":CASE,"pattern":PATTERN,"recipe":RECIPE,"manifest":MANIFEST}

if __name__=="__main__":
    for name, fields in SCHEMAS.items():
        document = {"$schema":"https://json-schema.org/draft/2020-12/schema",
                    "title":"Knowledge snapshot v1 " + name, **fields}
        (ROOT/"schemas"/(name+".schema.json")).write_text(
            json.dumps(document,indent=2)+"\n",encoding="utf-8",newline="\n")

