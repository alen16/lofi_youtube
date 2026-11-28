-- Launch the lofi pipeline resume script in the background
do shell script "chmod +x /Users/allenwu/git/lofi_youtube/scripts/run_pipeline_resume.command && nohup /bin/bash /Users/allenwu/git/lofi_youtube/scripts/run_pipeline_resume.command > /Users/allenwu/git/lofi_youtube/output/pipeline_manual_run.log 2>&1 &"
display dialog "Pipeline launched! Monitor: output/pipeline_manual_run.log" buttons {"OK"} default button "OK"
