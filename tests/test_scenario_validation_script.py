"""验证独立情景校验脚本隔离项目目录并核对文档 RMSE 容限。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ScenarioValidationScriptTests(unittest.TestCase):
    def test_cli_isolated_temp_home_and_documented_rmse(self):
        default_home = ROOT / 'data' / 'projects'

        def snapshot():
            if not default_home.exists():
                return None
            return sorted(str(path.relative_to(default_home)) for path in default_home.rglob('*'))

        before = snapshot()
        env = {key: value for key, value in os.environ.items() if key != 'WQ_PROJECT_HOME'}
        env.update({'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})
        result = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'validate_scenario_comparison.py')],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        rows = [json.loads(line) for line in result.stdout.splitlines()
                if line.strip().startswith('{')]
        self.assertEqual([row['synthetic_source_m'] for row in rows], [90., 150., 300.])
        self.assertEqual([row['compatible_m'] for row in rows], [[90.], [150.], [None, 300.]])
        self.assertTrue(all(row['matched'] == 43 for row in rows))
        self.assertEqual(snapshot(), before, '验证脚本不得写入默认 data/projects 目录')
