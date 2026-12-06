# eip7623-calldata-cost-sim

EIP-7623 calldata cost simulator in pure Python (zero dependencies).

EIP-7623, activated in the Pectra upgrade (May 2025), recalibrates calldata
pricing so data-heavy transactions pay more — shrinking the maximum possible
block size and its variance to make room for more blobs — while ordinary
compute-heavy users are unaffected.

## The rule

Calldata is one-dimensionalised into **tokens**:

```
tokens = zero_bytes + 4 * nonzero_bytes
```

and a transaction pays the greater of a standard cost and a floor cost:

```
standard = 21000 + 4 * tokens + execution_gas + creation_cost + access_list_cost
floor    = 21000 + 10 * tokens
gas_used = max(standard, floor)
```

- `creation_cost` = 32000 + 2 gas per 32-byte initcode word (EIP-3860).
- `access_list_cost` = 2400 per address + 1900 per storage key (EIP-2930).

## What that means

- **Data-heavy** transactions (little execution gas) hit the floor and
  effectively pay **10 gas per zero byte / 40 per nonzero byte**.
- **Compute-heavy** transactions keep the pre-Pectra **4 / 16** pricing.
- The floor binds exactly when `execution + creation + access_list < 6 * tokens`.

## Verified numbers

| Case | Pre-Pectra | Post-Pectra |
|---|---|---|
| 1,000 nonzero bytes, no execution | 37,000 | **61,000** (floor binds) |
| 1,000 nonzero bytes, 30,000 exec gas | 67,000 | 67,000 (floor does not bind) |
| 100 KB nonzero calldata, no execution | 1,621,000 | 4,021,000 |
| Max calldata in a 30M-gas block | ~7.5 MB | **~0.75 MB** (749,475 nonzero bytes) |

## Usage

```bash
python eip7623.py --demo   # before/after comparison
python eip7623.py --test   # run the doctests (40 passing)
```

```python
from eip7623 import gas_used, classify, max_calldata_bytes

gas_used(b"\xff" * 1000)              # 61000 — floor binds
gas_used(b"\xff" * 1000, execution_gas=30000)  # 67000 — compute-heavy
classify(b"\xff" * 1000)              # 'data-heavy'
max_calldata_bytes()                  # 749475 nonzero bytes per 30M-gas block
```

## Reference

- [EIP-7623: Increase calldata cost](https://eips.ethereum.org/EIPS/eip-7623)
  (`STANDARD_TOKEN_COST = 4`, `TOTAL_COST_FLOOR_PER_TOKEN = 10`).
