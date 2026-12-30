#!/bin/zsh -f
# Choose an existing, pinned PP-OCRv5 Mobile directory without copying the weights.
set -eu
umask 077
root="${0:A:h}"
if (( $# > 1 )); then
    print -u2 -r -- '用法：./选择本地模型.command [模型文件夹 | --default]'
    exit 2
fi
if (( $# )); then
    choice="$1"
else
    action="$(/usr/bin/osascript -e 'button returned of (display dialog "选择已有的 PP-OCRv5 Mobile 模型目录。校验后记住位置并启动工作台。恢复默认仅清除位置记录。" buttons {"取消", "恢复默认", "选择文件夹"} default button "选择文件夹" cancel button "取消")')" || exit 1
    if [[ "$action" == 恢复默认 ]]; then
        choice=--default
    else
        choice="$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "选择包含 det.onnx、det.yml、rec.onnx、rec.yml 的文件夹")')" || exit 1
    fi
fi
if [[ "$choice" == --default ]]; then
    exec "$root/启动工作台.command" --reset-paddle
fi
if [[ -z "$choice" || ! -d "$choice" ]]; then
    print -u2 -r -- '未找到模型文件夹。请确认外置盘已连接。'
    exit 2
fi
exec "$root/启动工作台.command" --select-paddle "${choice:A}"
