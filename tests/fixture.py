#!/usr/bin/env python3
import sys
import time
from pathlib import Path

frame = Path(sys.argv[1])
last = None
stream = frame.with_suffix(".stream").exists()
while True:
    screen = frame.read_text()
    if stream or screen != last:
        print("\033[2J\033[H" + screen, flush=True)
        last = screen
    time.sleep(0.2 if stream else 0.03)
