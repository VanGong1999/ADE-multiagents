"""Offline smoke of the installed package on the synthetic PDF with two receipts."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

here = Path(__file__).resolve().parent
root = here.parents[3]
meta = json.loads((here / "package.json").read_bytes())
wheel = root / "var/phase41-preview" / meta["wheel"]
assert hashlib.sha256(wheel.read_bytes()).hexdigest() == meta["wheel_sha256"]
with tempfile.TemporaryDirectory() as folder:
    target = Path(folder) / "installed"
    uv = shutil.which("uv")
    assert uv
    subprocess.run(
        [uv, "pip", "install", "--offline", "--no-deps", "--target", str(target), str(wheel)], check=True
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMNIOCR_")}
    env.update(PYTHONPATH=str(target), XDG_DATA_HOME=folder)
    code = """
import io,json
from contextlib import redirect_stdout, closing
from pathlib import Path
import pypdfium2 as pdfium
import omniocr
from omniocr.cli.main import main
from omniocr.data_factory.receipt import purchase_receipt
assert Path(omniocr.__file__).is_relative_to(Path('installed').resolve())
def run(cmd):
    with redirect_stdout(io.StringIO()) as out:
        status=main(cmd+['--var','state'])
    assert status==0,out.getvalue()[:200]
    return json.loads(out.getvalue())
with closing(pdfium.PdfDocument.new()) as pdf:
    for i in (6713,6714):
        with closing(pdfium.PdfDocument(purchase_receipt(seed=i).pdf)) as item:
            pdf.import_pages(item)
    pdf.save('pair.pdf')
first=run(['parse','pair.pdf','--auto-template','--languages','auto','--dpi','auto','--out','original'])
assert first['status']=='partial' and first['template_route']['reason']=='MULTIPLE_RECORDS'
source=json.loads(Path('original/result.json').read_text())
assert [p['render_dpi'] for p in source['document']['pages']]==[250,250]
plan=dict(revision=first["revision"],revision_sha256=first["revision_sha256"],
          ranges=[dict(start=i,end=i+1,template="purchase_receipt") for i in range(2)])
Path("plan.json").write_text(json.dumps(plan))
cmd=['doc','split',first['document_id'],'--plan','plan.json','--idempotency-key','smoke-1','--out','new']
second=run(cmd)
assert second["revision"]==2 and second["status"]=="succeeded"
assert run(cmd)["job_id"]==second["job_id"]
data=json.loads(Path("new/result.json").read_text())
assert source["page_artifacts"]==data["page_artifacts"] and not data["verification"]["auto_accept"]
fields={f["path"]:f for f in data["fields"]}
for j in range(2):
    for k in ("receipt_no","subtotal","tax_rate","tax_amount","total"):
        field=fields[f"records[{j}].{k}"]
        assert field["normalized"]==purchase_receipt(seed=6713+j).ground_truth["fields"][k],(k,field["reasons"])
        assert field["evidence"][0]["page_index"]==j
print(json.dumps(dict(installed=True,dpi=250,records=2,exact_with_evidence=10,
     source_pages_reused=True,replayed=True,revision=2,automatic_accept=False)))
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=folder, env=env, stdout=subprocess.PIPE, check=True
    )
    print(result.stdout.decode().strip())
