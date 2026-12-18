## Strategies

| Strategy | Faulty changes caught | Failing tests caught | Tests run | CI time (mean) | CI time (p50 / p90) |
|---|---:|---:|---:|---:|---:|
| all tests | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% / 100.0% |
| import graph | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% / 100.0% |
| coverage (file) | 99.4% | 99.4% | 58.6% | 51.0% | 53.8% / 77.4% |
| coverage (line) | 99.4% | 98.9% | 55.7% | 49.7% | 51.6% / 87.4% |
| history only | 81.7% | 70.2% | 58.4% | 50.3% | 53.8% / 68.6% |
| ranker | 55.4% | 39.3% | 37.8% | 36.6% | 41.6% / 70.0% |
| ranker + changed test files | 95.4% | 91.6% | 43.3% | 39.7% | 44.7% / 74.2% |
| coverage + ranker | 99.4% | 99.2% | 56.7% | 50.4% | 51.6% / 87.4% |
| hybrid (coverage+history+ranker) | 100.0% | 100.0% | 71.1% | 63.3% | 60.7% / 88.6% |
| random (same size as hybrid) | 61.1% | 38.0% | 69.7% | 69.2% | 71.9% / 93.3% |
| sift (policy + coverage) | 99.4% | 98.9% | 56.9% | 52.0% | 51.6% / 100.0% |
| sift (policy + hybrid) | 100.0% | 100.0% | 71.9% | 65.0% | 60.7% / 100.0% |

## Map staleness

| Strategy | Faulty changes caught | Failing tests caught | Tests run | CI time (mean) | CI time (p50 / p90) |
|---|---:|---:|---:|---:|---:|
| stale map: coverage, 0 PRs old | 99.4% | 98.9% | 55.7% | 49.7% | 51.6% / 87.4% |
| stale map, no line translation, 0 PRs old | 99.4% | 98.9% | 55.7% | 49.7% | 51.6% / 87.4% |
| stale map: coverage, 5 PRs old | 99.4% | 98.0% | 54.3% | 48.6% | 51.1% / 86.5% |
| stale map, no line translation, 5 PRs old | 99.4% | 96.0% | 54.1% | 48.4% | 51.1% / 86.5% |
| stale map: coverage, 15 PRs old | 98.9% | 95.9% | 52.8% | 46.4% | 49.6% / 86.4% |
| stale map, no line translation, 15 PRs old | 98.9% | 94.3% | 52.3% | 46.1% | 49.5% / 86.4% |
| stale map: coverage, 40 PRs old | 96.6% | 92.4% | 50.8% | 43.3% | 45.8% / 85.7% |
| stale map, no line translation, 40 PRs old | 96.0% | 89.3% | 47.3% | 41.1% | 42.4% / 85.7% |

## Ranker threshold sweep

| Threshold | Caught | Time |
|---:|---:|---:|
| 0.99 | 0.0% | 0.0% |
| 0.97 | 0.0% | 0.0% |
| 0.95 | 0.0% | 0.0% |
| 0.9 | 1.1% | 0.2% |
| 0.8 | 9.7% | 0.9% |
| 0.7 | 20.0% | 3.5% |
| 0.6 | 30.9% | 8.3% |
| 0.5 | 42.3% | 17.0% |
| 0.4 | 50.9% | 29.7% |
| 0.3 | 58.3% | 41.9% |
| 0.2 | 62.9% | 49.9% |
| 0.1 | 62.9% | 53.2% |
| 0.05 | 63.4% | 71.4% |
| 0.02 | 63.4% | 98.6% |
| 0.01 | 63.4% | 98.7% |
| 0.005 | 63.4% | 98.7% |
| 0.001 | 63.4% | 98.7% |

Counts: {"commits": 100, "commits_skipped": 0, "mutants": 495, "detectable": 349, "undetectable": 131, "broken_import": 14, "policy_full": 28, "policy_none": 0, "test_mutants": 0, "reverts_change": 1, "caught_only_by_new_tests": 97}

Ranker weights (standardized): {"cov_line_hit": 0.323, "cov_file_hit": 1.147, "graph_proximity": -0.157, "test_changed": 0.22, "name_match": -0.012, "cofail": 0.832, "fail_rate": 0.018, "log_change_size": 0.074, "log_duration": 0.05}
