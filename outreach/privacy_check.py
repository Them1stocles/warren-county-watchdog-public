"""Anonymous, metadata-only preflight before the private operations checkout."""
import subprocess
import sys
import time

OWNER = "Them1stocles"
OPERATIONS = "warren-county-watchdog-operations"
CONTROL = "warren-county-watchdog-public"
API = "https://api.github.com/repos"
WEB = "https://github.com"


def anonymous_head(url):
    # No curlrc, auth, cookies or redirects. Never download repository content.
    result = subprocess.run(
        ["curl", "-q", "--silent", "--head", "--proto", "=https", "--max-time", "8",
         "--output", "/dev/null", "--write-out", "%{http_code}", url],
        capture_output=True, text=True, timeout=12,
    )
    return int(result.stdout) if not result.returncode and result.stdout.isdigit() else 0


def verify(probe=anonymous_head, sleep=time.sleep):
    for origin in (API, WEB):
        channel = "API" if origin == API else "website"
        for attempt in range(2):
            control = probe(f"{origin}/{OWNER}/{CONTROL}")
            target = probe(f"{origin}/{OWNER}/{OPERATIONS}")
            print(f"Anonymous {channel} check {attempt+1}: public control HTTP {control}, operations HTTP {target}.", flush=True)
            if target == 404 and control == 200:
                return True
            # Any successful or redirecting target must stop the checkout.
            if 200 <= target < 400:
                return False
            if target not in (0, 403, 404, 429) and not 500 <= target < 600:
                return False
            if attempt == 0:
                sleep(3)
    return False


if __name__ == "__main__":
    if not verify():
        sys.exit("Could not verify anonymous inaccessibility. Private checkout stopped.")
