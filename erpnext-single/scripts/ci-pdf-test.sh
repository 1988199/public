#!/usr/bin/env bash
# 中文 PDF 首次打印验证：无外网容器内走 Frappe 默认 Chrome 渲染与 wkhtmltopdf，
# 提取 PDF 文字断言中文可读。不以二进制版本或非空 PDF 代替。
set -Eeuo pipefail

image="${1:?用法: ci-pdf-test.sh <image>}"
container="myerp-pdf-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
site_name="${CI_SITE_NAME:-ci.localhost}"
workdir="$(mktemp -d)"

cleanup() {
  docker rm -f -v "${container}" >/dev/null 2>&1 || true
  rm -rf "${workdir}"
}
trap cleanup EXIT

docker run --detach --network none \
  --name "${container}" \
  --env SITE_NAME="${site_name}" \
  "${image}" >/dev/null

status=starting
for _ in $(seq 1 120); do
  status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "${container}")"
  [[ "${status}" == healthy ]] && break
  if [[ "$(docker inspect --format '{{.State.Running}}' "${container}")" != true ]]; then
    docker logs "${container}" >&2
    echo "PDF 测试容器在初始化前退出。" >&2
    exit 1
  fi
  sleep 10
done
[[ "${status}" == healthy ]] || { docker logs "${container}" >&2; echo "PDF 测试容器未 healthy：${status}" >&2; exit 1; }

# 预装 Chromium 链接与 wkhtmltopdf、中文字体必须就位。
docker exec "${container}" test -x /home/frappe/frappe-bench/chromium/chrome-linux/headless_shell
docker exec "${container}" wkhtmltopdf --version
docker exec "${container}" bash -lc "fc-list | grep -i 'noto sans sc' | head -1"

cat >"${workdir}/make_pdf.py" <<'PYEOF'
import sys

import frappe

site = sys.argv[1]
frappe.init(site=site, sites_path="/home/frappe/frappe-bench/sites")
frappe.connect()
frappe.set_user("Administrator")

html = """
<html><head><meta charset="utf-8"></head><body>
<h1>中文打印测试单</h1>
<p>广州嵘创技术有限公司，空水冷冷源机销售结算，含税总计人民币壹拾贰万陆仟元整。</p>
</body></html>
"""

from frappe.utils.pdf import get_pdf

pdf = get_pdf(html)
assert pdf[:4] == b"%PDF", "Chrome 渲染未返回 PDF"
with open("/tmp/chrome-cn.pdf", "wb") as fh:
    fh.write(pdf)
print(f"chrome pdf bytes: {len(pdf)}")
PYEOF

docker cp "${workdir}/make_pdf.py" "${container}:/tmp/make_pdf.py"
docker exec -u frappe -w /home/frappe/frappe-bench "${container}" \
  env/bin/python /tmp/make_pdf.py "${site_name}"
docker cp "${container}:/tmp/chrome-cn.pdf" "${workdir}/chrome-cn.pdf"

cat >"${workdir}/wk.html" <<'HTMLEOF'
<html><head><meta charset="utf-8"></head><body>
<h1>中文打印测试单</h1>
<p>广州嵘创技术有限公司，空水冷冷源机销售结算，含税总计人民币壹拾贰万陆仟元整。</p>
</body></html>
HTMLEOF
docker cp "${workdir}/wk.html" "${container}:/tmp/wk.html"
docker exec "${container}" wkhtmltopdf --encoding utf-8 --enable-local-file-access /tmp/wk.html /tmp/wk-cn.pdf
docker cp "${container}:/tmp/wk-cn.pdf" "${workdir}/wk-cn.pdf"

python3 -m pip install --quiet pypdf
python3 - "${workdir}" <<'PYEOF'
import shutil
import subprocess
import sys
from pathlib import Path

from pypdf import PdfReader


def extract(path):
    # Chrome 子集字体可能缺 ToUnicode，pypdf 提取为空字节；优先 poppler。
    if shutil.which("pdftotext"):
        out = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(path), "-"],
            capture_output=True, text=True,
        )
        if out.returncode == 0 and out.stdout.strip("\x00 \n"):
            return out.stdout
    return "".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)


for name in ("chrome-cn.pdf", "wk-cn.pdf"):
    text = extract(Path(sys.argv[1]) / name)
    assert "中文打印测试单" in text, f"{name} 提取文字缺中文标题：{text[:200]!r}"
    assert "空水冷冷源机" in text, f"{name} 提取文字缺中文正文：{text[:200]!r}"
    print(f"{name} 中文提取验证通过")
PYEOF

echo "中文 PDF 验证通过：无外网首次 Chrome 打印与 wkhtmltopdf 均可读中文。"
