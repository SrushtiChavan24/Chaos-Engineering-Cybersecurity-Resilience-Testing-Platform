# Phase 5 — Security Testing

**Status:** ✅ Implemented (unprotected baseline + in-memory per-pod rate limit + hardened verification)

## What This Phase Covers
Proving the "safe when a threat tries to enter" pillar with a real, measurable before/after: an unprotected `/login` endpoint gets attacked and broken, then protected and re-attacked to prove the fix works.

## What To Do
1. `security/bruteforce_test.py` sends repeated login attempts against `/login` with varying credentials.
   `--url` takes the **base** URL (the script appends `/login` itself):
   ```bash
   python security/bruteforce_test.py --url http://<service-url> --attempts 200 --mode before
   ```
2. Run it against the **unprotected** app (`RATE_LIMIT_ENABLED=false`, as in `k8s/deployment.yaml`)
   and record: total attempts sent, how many were processed by the server (e.g., 200/200), and how
   long the run took. This writes `results/security_before.json` and refuses to overwrite an
   existing baseline unless `--overwrite-baseline` is passed.
3. Protection is the existing in-memory, per-pod limiter in `app/app.py` (`RATE_LIMIT_ENABLED`,
   `RATE_LIMIT_MAX = 5`, `RATE_LIMIT_WINDOW_SECONDS = 60`, HTTP 429 when exceeded). No third-party
   rate-limiting library is used; `Flask-Limiter` must not be added.
4. Redeploy the updated app (rebuild image, `kubectl rollout restart` or re-apply the Deployment,
   or `kubectl set env deployment/target-app RATE_LIMIT_ENABLED=true` followed by a rollout).
5. Re-run `security/bruteforce_test.py` against the **protected** endpoint and record the new numbers
   (e.g., blocked with HTTP 429 after the per-pod allowance is exhausted):
   ```bash
   python security/bruteforce_test.py --url http://<service-url> --attempts 200 --mode after
   ```
   This writes `results/security_after.json`, kept separate from the baseline so a protected run can
   never be mistaken for the unprotected measurement. Network-error rule: if no request reaches the
   target, or more than 5% of attempts end in network errors, the security pillar FAILs
   (an unreachable target cannot pass).
6. (Optional, stronger) Run OWASP ZAP as an automated scanner against the app for a broader vulnerability pass beyond just the brute-force case, and note any additional findings

## What To Expect
- **Before:** all (or nearly all) brute-force attempts succeed/are processed by the server — e.g., "200/200 requests processed, no blocking"
- **After:** the same script gets blocked well before completion — e.g., "blocked after attempt 20, remaining 180 requests rejected with 429"
- This is your cleanest, most presentation-ready before/after result in the whole project — it's the kind of result that visually demos well ("watch the attack succeed... now watch it fail")

## Contribution to the Overall System
This is the third pillar ("security resilience") turned into evidence, and it's the strongest kind of evidence in the whole project because it's a direct causal before/after on the *same* endpoint, with the *same* attack script, only the app code changed. It's also the piece most reviewers/evaluators will find intuitively easy to grasp and be impressed by, even without deep security background.

## Code / Function Reference
- `security/bruteforce_test.py` — sends N login attempts, logs success/failure counts, timing, and
  network errors; `--mode before` writes `results/security_before.json` (never overwritten without
  `--overwrite-baseline`), `--mode after` writes `results/security_after.json`
- `app/app.py` — existing in-memory per-pod limiter on `/login` (`RATE_LIMIT_ENABLED`,
  `RATE_LIMIT_MAX = 5`, `RATE_LIMIT_WINDOW_SECONDS = 60`, HTTP 429 when exceeded);
  no third-party rate-limiting library is used
- Optional: OWASP ZAP scan config/report
- Output: `results/security_before.json` / `results/security_after.json` with attempt counts, block point, timing, and network errors, for direct before/after comparison in Phase 8

## How It Fits the Architecture
Maps to the **Security/threat simulation** row. Its "before" run establishes a baseline vulnerability; its "after" run is the proof that a real fix was applied and verified — not just claimed. This before/after pair is a direct input to the Phase 6 orchestrator's pass/fail scoring.
