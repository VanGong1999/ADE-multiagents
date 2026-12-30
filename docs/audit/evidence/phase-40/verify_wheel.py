"""Offline smoke of the installed package on the conflicting synthetic receipt."""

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
wheel = root / "var/phase40-verified" / meta["wheel"]
assert hashlib.sha256(wheel.read_bytes()).hexdigest() == meta["wheel_sha256"]
receipt = root / "web/src/assets/eval/receipt-4.pdf"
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
import hashlib,io,json,sys
from contextlib import redirect_stdout
from pathlib import Path
import omniocr
from omniocr.cli.main import main
from omniocr.exports.formats import render_jsonl
assert Path(omniocr.__file__).is_relative_to(Path('installed').resolve())
with redirect_stdout(io.StringIO()):
    assert main(['parse',sys.argv[1],'--auto-template','--languages','auto','--var','state','--out','out'])==0
doc=json.loads(Path('out/result.json').read_bytes())
assert doc["template_route"]["label"]=="purchase_receipt"
total=next(f for f in doc["fields"] if f['name']=='total')
assert 'RECEIPT_HOLD' in total["reasons"] and total['normalized'] is None
Path('result.jsonl').write_bytes(render_jsonl(doc))
command=['retrieve','result.jsonl','--query','含税合计']
with redirect_stdout(io.StringIO()) as response:
    assert main(command)==0
assert not json.loads(response.getvalue())["hits"]
with redirect_stdout(io.StringIO()) as response:
    assert main(command+['--review-only'])==0
hits=json.loads(response.getvalue())["hits"]
assert hits and all(r['requires_review'] and r['source_sha256']==hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest() for r in hits)
print(json.dumps(dict(auto_template=doc["template_route"]["label"],total_held=True,source_matched=True,review_hits=len(hits),accepted_hits=0,installed=True)))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(receipt)], cwd=folder, env=env, stdout=subprocess.PIPE, check=True
    )
    print(result.stdout.decode().strip())
