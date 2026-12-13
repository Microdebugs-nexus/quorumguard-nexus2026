# Person 1 – Warehouse Simulation & Scenarios

## 1. Overview

The Simulation Module is designed to generate deterministic synthetic warehouse events to test and evaluate the QUORUMGUARD system.

It simulates different warehouse operating conditions, including normal operations, high-stress situations, and exceptional disruptions.

All generated events and quantities are synthetic and are intended for testing purposes only.

## 2. Simulation Scenarios

The simulator supports three warehouse scenarios:

### Normal Scenario
- Represents mostly stable warehouse operations.
- Generates occasional background events.
- Introduces a small number of controlled inventory discrepancies.

### Stress Scenario
- Simulates more frequent warehouse discrepancies.
- Generates increased background events.
- Includes a short scanner-glitch burst in Zone B.

### Exception Scenario
- Simulates sudden multi-shelf disruptions.
- Introduces recurring stock discrepancies.
- Includes a higher rate of scanner-glitch events.

## 3. Event Generation

The simulator generates warehouse events using:
- Poisson-based random event generation.
- Background operational noise.
- Controlled fault signals.
- Scanner-glitch events.
- Manual anomaly injection.

Supported event sources include:
- Picker
- Scanner
- WMS User

A configurable random seed ensures reproducible simulation results.

## 4. Fault and Anomaly Injection

The simulator introduces controlled inventory discrepancies to evaluate the system's ability to identify unusual warehouse activities.

It also supports manual anomaly injection for testing specific event types.

The `ground_truth()` function provides information about planted faults and their detection timestamps.

## 5. Performance Evaluation

The simulation calculates the following metrics:

- Total events
- Total alerts
- True positives (TP)
- False positives (FP)
- False negatives (FN)
- Precision
- Recall
- F1-score
- Detection latency
- Corrected and rejected audits

## 6. Benchmarking

The `run_all()` function performs repeated simulations using multiple random seeds.

It evaluates all three scenarios and compares the proposed quorum-based approach with a threshold-only configuration.

A threshold sensitivity sweep evaluates five threshold values:

- 8
- 10
- 12
- 14
- 16

The simulator also includes a decay demonstration comparing clustered signals with widely spaced signals.

## 7. Running the Simulator

Run the following command from the project directory:

```bash
python simulator.py
```

The simulator generates a JSON report containing scenario results, benchmark metrics, threshold comparisons, and decay demonstration results.

## 8. Running Tests

Run the simulation and engine unit tests using:

```bash
python -m unittest discover -s tests -v
```

## 9. Data Disclaimer

All simulation data is synthetic. The reported results describe the configured simulator and do not represent measured performance in a real warehouse.
