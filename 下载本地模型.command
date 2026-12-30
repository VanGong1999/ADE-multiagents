#!/bin/zsh -f
set -eu
umask 077
root="${0:A:h}"
if (( $# > 1 )); then
    print -u2 -r -- '用法：./下载本地模型.command [存放模型的父目录]'
    exit 2
fi
if (( $# )); then
    choice="$1"
else
    choice="$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "从 Hugging Face 下载 PP-OCRv5 Mobile（约 22 MB），保存在所选位置的 ppocrv5-mobile 子目录。续传时请选择上次的位置。")')" || exit 1
fi
if [[ -z "$choice" || ! -d "$choice" ]]; then
    print -u2 -r -- '未找到目标文件夹。请确认外置盘已连接。'
    exit 2
fi
exec "$root/启动工作台.command" --install-paddle "${choice:A}"
