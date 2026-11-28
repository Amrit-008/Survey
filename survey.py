"""Run PulseSurvey locally:  python survey.py"""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "api", "index.py"), run_name="__main__")
