#!/bin/zsh -f
set -eu
data="${OMNIOCR_MAC_HOME:-$HOME/Library/Application Support/OmniOCR-Hub}"
key="$data/workbench/cli/api_key"
if [[ ! -s "$key" || ! -f "$key" || -L "$key" ]]; then
    print -u2 -r -- '请先打开「启动工作台.command」，等到工作台准备好再打开登录文件。'
    exit 1
fi
print -r -- '仅复制到刚刚启动的本机工作台。请勿编辑、分享或上传密钥。'
exec /usr/bin/open -a TextEdit "$key"
