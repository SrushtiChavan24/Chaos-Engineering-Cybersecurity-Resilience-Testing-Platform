// Load test — run with:
//   k6 run --env BASE_URL=http://<service-url> load_test.js
// Writes a JSON summary to results/results_phase3.json so the orchestrator can
// read it programmatically. The destination is independent of the directory k6
// is started from — see summaryPath() below.

import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://127.0.0.1:5000';

// k6 resolves a *relative* handleSummary() key against the current working
// directory, so '../results/results_phase3.json' only worked when k6 happened
// to be run from load-testing/. Instead:
//   * the orchestrator passes an absolute path in K6_SUMMARY_PATH, or
//   * a manual run resolves the path relative to THIS script file with
//     import.meta.resolve(), converted from a file:// URL to a filesystem path.
// (Verified against k6 v2.2.0: a raw file:// URL and its /C:/... Windows form
// are both rejected as summary destinations.)
function toFilesystemPath(url) {
  let path = url.replace(/^file:\/\//, '');
  if (/^\/[A-Za-z]:\//.test(path)) {
    path = path.slice(1); // file:///C:/x -> /C:/x -> C:/x
  }
  return path;
}

function summaryPath() {
  if (__ENV.K6_SUMMARY_PATH) {
    return __ENV.K6_SUMMARY_PATH;
  }
  try {
    return toFilesystemPath(import.meta.resolve('../results/results_phase3.json'));
  } catch (err) {
    // k6 builds without import.meta.resolve(): say so rather than silently
    // writing somewhere unexpected.
    console.warn('Could not resolve the summary path from the script location; ' +
      'falling back to ../results/results_phase3.json. Run k6 from load-testing/ ' +
      'or set K6_SUMMARY_PATH to an absolute path.');
    return '../results/results_phase3.json';
  }
}

export const options = {
  stages: [
    { duration: '30s', target: 20 },
    { duration: '30s', target: 50 },
    { duration: '30s', target: 100 },
    { duration: '30s', target: 0 },
  ],
  thresholds: {
    http_req_duration: ['p(95)<500'],
    http_req_failed: ['rate<0.05'],
  },
};

export default function () {
  const res = http.get(`${BASE_URL}/data`);
  check(res, {
    'status is 200': (r) => r.status === 200,
    'response time < 500ms': (r) => r.timings.duration < 500,
  });
  sleep(0.5);
}

export function handleSummary(data) {
  // The default text summary is suppressed by the empty `stdout` entry; the
  // JSON file below is what the orchestrator reads and scores.
  return {
    [summaryPath()]: JSON.stringify(data, null, 2),
    stdout: '',
  };
}
