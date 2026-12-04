"""Pause production code at a known instruction so the external test can kill its container."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, "/opt/cue")
from cue import controller, patches, service


def pause(point):
    signal = Path("/tmp") / ("arm-" + point)
    if signal.exists():
        signal.unlink()
        (Path("/tmp") / ("reached-" + point)).touch()
        while True:
            time.sleep(1)


cleanup = controller.Controller.cleanup


def during_cleanup(self, task):
    pause("cleanup-" + task)
    return cleanup(self, task)


stage = patches.stage_replacement


def during_application(staged, item):
    pid = staged.name.removeprefix(".cue-write-")
    if staged.with_name(".cue-backup-" + pid).exists():
        pause("apply-" + pid)
    return stage(staged, item)


controller.Controller.cleanup = during_cleanup
patches.stage_replacement = during_application
asyncio.run(service.serve(json.loads(os.environ["CUE_CONFIG"])))
