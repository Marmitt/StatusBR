"""Build the Lambda checker's package: build/checker-lambda.zip.

    .venv/bin/python deploy/lambda/build.py          # build the zip
    .venv/bin/python deploy/lambda/build.py --lock   # re-pin requirements-lambda.txt

The zip holds lambda_handler.py, probe.py, sites.py and the packages pinned in
requirements-lambda.txt, installed for Lambda's platform (Linux on ARM,
Python 3.12). pip checks every download against its pinned hash and installs
only ready-made wheels, so no package's setup code runs on this machine.

The same inputs always give the same zip, byte for byte: files in a fixed
order, a fixed date and fixed permissions. Terraform compares the zip's hash to
decide whether the function changed, so a zip that differed on every build
would look like a new release every time.

To update httpx: change it in requirements.txt, run --lock, review the diff of
requirements-lambda.txt, run the tests, then build.
"""

import base64
import hashlib
import shutil
import subprocess  # noqa: S404 - runs pip with fixed arguments, no shell
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULES = ("lambda_handler.py", "probe.py", "sites.py")
REQUIREMENTS = ROOT / "requirements-lambda.txt"
OUT = ROOT / "build" / "checker-lambda.zip"
PLATFORM = [
    "--platform", "manylinux2014_aarch64",
    "--python-version", "3.12",
    "--implementation", "cp",
    "--only-binary=:all:",
]  # fmt: skip
FIXED_DATE = (1980, 1, 1, 0, 0, 0)  # the earliest date a zip can hold
LOCK_HEADER = """\
# Only what the Lambda checker needs: httpx and what httpx pulls in.
# Pinned by hash, so pip refuses any file that differs from the one reviewed
# (--require-hashes is implied once every line has a hash). Same versions as
# requirements.txt (a test checks httpx matches). To update, see
# deploy/lambda/build.py.
"""


def pip(*args):
    subprocess.run([sys.executable, "-m", "pip", *args], check=True)  # noqa: S603


def build():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        # --no-deps: install exactly the pinned list, never something extra.
        pip(
            "install", "--quiet", "--no-deps", "--no-compile",
            "--require-hashes", "--target", tmp, *PLATFORM,
            "-r", str(REQUIREMENTS),
        )  # fmt: skip
        for name in MODULES:
            shutil.copy(ROOT / name, target / name)
        # Command-line launchers (bin/) and caches are not needed to import.
        shutil.rmtree(target / "bin", ignore_errors=True)
        files = sorted(
            p for p in target.rglob("*") if p.is_file() and "__pycache__" not in p.parts
        )
        OUT.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(OUT, "w") as zf:
            for path in files:
                info = zipfile.ZipInfo(path.relative_to(target).as_posix(), FIXED_DATE)
                info.external_attr = 0o644 << 16  # rw-r--r--, nothing executable
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, path.read_bytes(), compresslevel=9)
    digest = hashlib.sha256(OUT.read_bytes()).digest()
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size} bytes, {len(files)} files")
    print(f"sha256 (hex):    {digest.hex()}")
    # The form Terraform's filebase64sha256() and the Lambda API show.
    print(f"sha256 (base64): {base64.b64encode(digest).decode()}")


def lock():
    httpx = next(
        line.split("==")[1].strip()
        for line in (ROOT / "requirements.txt").read_text().splitlines()
        if line.startswith("httpx==")
    )
    with tempfile.TemporaryDirectory() as tmp:
        pip("download", "--quiet", "--dest", tmp, *PLATFORM, f"httpx=={httpx}")
        lines = [LOCK_HEADER]
        for wheel in sorted(Path(tmp).glob("*.whl")):
            name, version = wheel.name.split("-")[:2]
            sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
            lines.append(f"{name}=={version} \\\n    --hash=sha256:{sha}\n")
    REQUIREMENTS.write_text("".join(lines))
    print(f"wrote {REQUIREMENTS.relative_to(ROOT)}; review the diff before building")


if __name__ == "__main__":
    lock() if "--lock" in sys.argv else build()
