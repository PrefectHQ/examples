"""Run the demo and the sensor and report tests in the example's CI environment."""

import subprocess
import sys

if __name__ == "__main__":
    subprocess.run([sys.executable, "demo.py"], check=True)
    subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], check=True
    )
