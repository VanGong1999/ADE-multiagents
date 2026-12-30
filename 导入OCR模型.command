#!/bin/zsh -f
set -eu
umask 077
root="${0:A:h}"
python="$root/var/launcher/env/bin/python"
data="${OMNIOCR_MAC_HOME:-$HOME/Library/Application Support/OmniOCR-Hub}"
work="$data/workbench"
if [[ "${1:-}" == --workspace && $# -ge 2 ]]; then
    work="$2"
    shift 2
fi
if (( $# > 1 )); then
    print -u2 -r -- '用法：./导入OCR模型.command [--workspace 工作区] [模型配置.json]'
    exit 2
fi
if [[ ! -x "$python" || ! -s "$work/cli/api_key" ]]; then
    print -u2 -r -- '请先运行同一目录的「启动工作台.command」并确认工作区。'
    exit 1
fi
print -r -- "目标工作区  ${work:A}"
print -r -- '仅选择自己生成的配置，确认本机模型服务可信且不会转发文档。'
if (( $# )); then
    file="$1"
else
    file="$(/usr/bin/osascript -e 'POSIX path of (choose file with prompt "选择自己生成的 OCR 模型配置" of type {"public.json"})')" || exit 1
fi
if [[ ! -f "$file" || -L "$file" ]]; then
    print -u2 -r -- '请选择本地 JSON 文件。'
    exit 1
fi
if "$python" -I -m omniocr.cli.main models import "${file:a}" --var "${work:a}"; then
    print -r -- '已导入配置。请等待任务完成，重启工作台后在「导入」页试读样张。'
else
    print -u2 -r -- '未导入。请核对配置、别名和服务端口。同名配置有变化时请改用新别名。'
    exit 1
fi
