#!/bin/zsh -f
# Launch only the local CPU profile. Never put a login key in a URL or terminal output.
set -eu
umask 077
cd "${0:A:h}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
unset VIRTUAL_ENV PYTHONHOME PYTHONPATH
data="${OMNIOCR_MAC_HOME:-$HOME/Library/Application Support/OmniOCR-Hub}"
export OMNIOCR_MAC_HOME="$data"
print -r -- "OmniOCR Hub · macOS · 本地 CPU"
if (( ${argv[(I)--workspace]} || ${argv[(I)--workspace=*]} )); then
    print -r -- "自定义工作区请使用下方 key_file 指定的登录文件。"
else
    print -r -- "工作区  $data/workbench"
    print -r -- "登录时双击同一目录下的「打开登录文件.command」，复制密钥至本机登录框。"
fi
print -r -- "保持窗口打开。任务完成后按 Ctrl+C 停止工作台。"
args=(--workspace "$data/workbench" --mac-launcher)
if [[ "${OMNIOCR_MAC_BROWSER:-1}" == 1 ]]; then
    args+=(--open-browser)
fi
if [[ -x var/launcher/env/bin/python && -f var/launcher/env/.ready ]]; then
    exec var/launcher/env/bin/python -I tools/workbench.py "${args[@]}" "$@"
fi
if ! command -v uv >/dev/null; then
    print -u2 -r -- '首次启动需要 uv。安装指南 https://docs.astral.sh/uv/getting-started/installation/'
    print -u2 -r -- '已使用 Homebrew 的用户可在终端执行 brew install uv，然后重新打开本文件。'
    exit 2
fi
print -r -- '首次启动将准备 Python 3.12、项目依赖和 PP-OCRv5 Mobile。'
if (( ${argv[(I)--offline]} )); then
    export UV_OFFLINE=1
fi
exec uv run --no-config --no-project --python 3.12 python -I tools/workbench.py "${args[@]}" "$@"
