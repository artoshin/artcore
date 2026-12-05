#!/usr/bin/env python3
"""ArtCoin -- Test runner"""
import sys, os, subprocess, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

GREEN = "\033[92m"; RED = "\033[91m"; YELLOW = "\033[93m"
BOLD  = "\033[1m";  RESET = "\033[0m"

TEST_FILES = None   # found dynamically below -- a hardcoded
                    # list kept "falling behind" every time a new test file
                    # was added (most of the 14 files added this session
                    # weren't in it, so it never ran them at all)

def discover_test_files(project_root):
    return sorted(
        f for f in os.listdir(project_root)
        if f.startswith("test_") and f.endswith(".py")
    )

def run():
    print(f"\n{BOLD}ArtCoin Test Suite{RESET}")
    print("═" * 50)
    project_root = os.path.dirname(os.path.abspath(__file__))

    check = subprocess.run([sys.executable, "-c", "import pytest"],
                           capture_output=True, text=True)
    if check.returncode != 0:
        print(f"  {RED}pytest is not installed.{RESET} "
              f"To run tests: pip install -r requirements-dev.txt")
        sys.exit(1)

    test_files = discover_test_files(project_root)
    passed = failed = skipped = 0
    start  = time.time()

    for tf in test_files:
        path = os.path.join(project_root, tf)
        print(f"\n  {YELLOW}▶ {tf}{RESET}")
        r = subprocess.run(
            [sys.executable, "-m", "pytest", path, "-v", "--tb=short"],
            capture_output=True, text=True,
            cwd=project_root)
        # Parse results
        for line in r.stdout.splitlines():
            if "PASSED" in line:
                passed += 1
                print(f"    {GREEN}✓{RESET} {line.split('::')[-1].split(' ')[0]}")
            elif "FAILED" in line:
                failed += 1
                print(f"    {RED}✗{RESET} {line}")
            elif "SKIPPED" in line:
                skipped += 1
                print(f"    {YELLOW}~{RESET} {line.split('::')[-1]}")
            elif "error" in line.lower() and "import" not in line.lower():
                print(f"    {RED}{line}{RESET}")

    elapsed = time.time() - start
    print(f"\n{'═'*50}")
    print(f"  {GREEN}Passed : {passed}{RESET}")
    if failed: print(f"  {RED}Failed : {failed}{RESET}")
    if skipped: print(f"  {YELLOW}Skipped: {skipped}{RESET}")
    print(f"  Time   : {elapsed:.2f}s")
    print(f"{'═'*50}\n")
    return failed == 0

if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
