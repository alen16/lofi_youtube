#!/bin/bash
# Resume/run the daily lofi pipeline by hand (double-clickable). Auth is ADC — no key file.
cd /Users/allenwu/git/lofi_youtube
/Users/allenwu/opt/anaconda3/envs/llm_sample/bin/python3 scripts/daily_lofi_pipeline.py "$@"
