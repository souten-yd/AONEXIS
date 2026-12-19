#!/usr/bin/env python3
"""speech/venv_locks.py の行を作る（版を上げるとき）。PyPI の JSON（公開のメタデータ）だけを読み、部品は取らない。
使い方: python3 -I scripts/gen_venv_lock.py onnxruntime==1.32.0 numpy==2.5.5 ...
対象は CPython 3.12・linux x86_64 の wheel（cp312 の manylinux か py3-none-any）。"""
import json
import sys
import urllib.request

for spec in sys.argv[1:]:
    name, version = spec.split("==", 1)
    request = urllib.request.Request(f"https://pypi.org/pypi/{name}/{version}/json", headers={"User-Agent": "venv-lock-gen/1"})
    files = json.load(urllib.request.urlopen(request, timeout=30))["urls"]
    wheels = [f for f in files if f["packagetype"] == "bdist_wheel" and "manylinux" in f["filename"] + "-" and
              "x86_64" in f["filename"] and ("-cp312-cp312-" in f["filename"] or "-py3-none-" in f["filename"])
              or f["filename"].endswith("-py3-none-any.whl")]
    if len(wheels) != 1:
        sys.exit(f"{spec}: 対象の wheel が {len(wheels)} 個（{[w['filename'] for w in wheels]}）。手で選ぶ")
    print(f'        ("{name}", "{version}", "{wheels[0]["digests"]["sha256"]}"),   # {wheels[0]["filename"]}')
