#!/bin/zsh -f
# Run the installed CPU pipeline on a synthetic document without opening a workspace.
set -eu
umask 077
cd "${0:A:h}"
unset VIRTUAL_ENV PYTHONHOME PYTHONPATH
export OMNIOCR_MAC_HOME="${OMNIOCR_MAC_HOME:-$HOME/Library/Application Support/OmniOCR-Hub}"
print -r -- "OmniOCR Hub · 离线检查 · 不下载模型，不打开原工作区"
if [[ ! -x var/launcher/env/bin/python || ! -f var/launcher/env/.ready ]]; then
    print -u2 -r -- "缺少本机运行环境。首次使用请双击「启动工作台.command」。跨盘复制时请保留 var/launcher 和原 Python 运行时。"
    exit 2
fi
exec var/launcher/env/bin/python -I tools/workbench.py --mac-launcher --check-offline
