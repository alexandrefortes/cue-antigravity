"""Keep Docker's default syscall profile and support the native Linux sandbox."""
import json
import sys

profile = json.load(sys.stdin)
# These calls require authority in the newly created user namespace. The
# provider has no capabilities in Docker's original namespaces.
profile["syscalls"].append({
    "names": ["mount", "pivot_root", "sethostname", "umount2", "unshare"],
    "action": "SCMP_ACT_ALLOW",
})
# The sandbox uses clone() to create its child user namespace. Do not change
# Docker's clone3 fallback or admit clone calls without the USER flag here.
for index, arches in ((0, ["amd64", "arm64"]), (1, ["s390", "s390x"])):
    profile["syscalls"].append({
        "names": ["clone"],
        "action": "SCMP_ACT_ALLOW",
        "args": [{"index": index, "value": 0x10000000, "valueTwo": 0x10000000,
                  "op": "SCMP_CMP_MASKED_EQ"}],
        "includes": {"arches": arches},
    })
print(json.dumps(profile))
