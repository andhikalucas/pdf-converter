#!/bin/zsh -f
CDPATH= builtin cd -P -- "${0:A:h}" || exit 1
if [[ -x .venv/bin/python ]]; then
    exec .venv/bin/python app.py
else
    exec python3 app.py
fi
