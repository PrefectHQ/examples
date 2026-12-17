import subprocess
import sys

if __name__ == "__main__":
    for script in ("main.py", "analytics_demo.py"):
        subprocess.run([sys.executable, script], check=True)
