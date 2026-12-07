"""EIP-7623: increase calldata cost (Pectra, May 2025) — simulator.

EIP-7623 recalibrates calldata pricing so that data-heavy transactions pay
more, shrinking the maximum possible block size (and its variance) to make
room for more blobs, without touching ordinary compute-heavy users.

The EIP one-dimensionalises calldata into *tokens* and prices a transaction
as the greater of a standard cost and a floor cost:

    tokens = zero_bytes + 4 * nonzero_bytes
    standard = 21000 + 4 * tokens + execution_gas + creation_cost + access_list_cost
    floor    = 21000 + 10 * tokens
    gas_used = max(standard, floor)

where ``creation_cost`` is 32000 + 2 * ceil(len(calldata) / 32) for contract
creation (EIP-3860 initcode words) and 0 otherwise, and the access-list cost
is 2400 per address + 1900 per storage key (EIP-2930).

Consequences (all verified against the EIP text / Pectra behaviour):

* A data-heavy transaction (little execution gas) hits the floor and
  effectively pays 10 gas per zero byte / 40 gas per nonzero byte — the
  "10/40" pricing. A compute-heavy transaction stays on the old 4/16 pricing.
* The floor binds exactly when ``execution + creation + access_list < 6 * tokens``.
* A 1,000-nonzero-byte call with ~no execution costs 61,000 gas
  (floor: 21000 + 10 * 4000) instead of the pre-Pectra 37,000.
* Worst-case calldata in a 30M-gas block drops from ~7.5 MB to ~0.75 MB
  (30,000,000 / 40 gas per nonzero byte).

Pure Python, zero dependencies. Run the doctests with
``python -m doctest eip7623.py -v`` or ``python eip7623.py --test``.
"""

from __future__ import annotations

import argparse
import math

# --- EIP-7623 constants (Final, activated in Pectra) -----------------------

#: Base cost of any transaction.
G_TX = 21_000
#: Cost of contract creation (EIP-3860 initcode words add 2 gas each on top).
G_TXCREATE = 32_000
#: Gas per calldata token under the standard (pre-Pectra) pricing.
STANDARD_TOKEN_COST = 4
#: Gas per calldata token under the floor pricing.
TOTAL_COST_FLOOR_PER_TOKEN = 10
#: EIP-2930 access-list entry costs.
G_ACCESS_LIST_ADDRESS = 2_400
G_ACCESS_LIST_STORAGE_KEY = 1_900
#: EIP-3860 initcode word cost.
INITCODE_WORD_COST = 2
#: Gas limit used for the worst-case block-size examples (30M).
DEFAULT_BLOCK_GAS_LIMIT = 30_000_000


def count_bytes(data: bytes) -> tuple[int, int]:
    """Return ``(zero_bytes, nonzero_bytes)`` in *data*.

    >>> count_bytes(b"\\x00\\x00\\xff\\x00")
    (3, 1)
    >>> count_bytes(b"")
    (0, 0)
    """
    zero = data.count(0)
    return zero, len(data) - zero


def tokens_in_calldata(data: bytes) -> int:
    """Calldata tokens: one per zero byte, four per nonzero byte.

    >>> tokens_in_calldata(b"\\x00" * 100)
    100
    >>> tokens_in_calldata(b"\\xff" * 100)
    400
    >>> tokens_in_calldata(bytes([0, 1, 0, 2, 3]))
    14
    """
    zero, nonzero = count_bytes(data)
    return zero + 4 * nonzero


def calldata_cost_standard(data: bytes) -> int:
    """Pre-Pectra calldata cost: 4 gas per token (4/zero byte, 16/nonzero).

    >>> calldata_cost_standard(b"\\xff" * 1000)
    16000
    >>> calldata_cost_standard(b"\\x00" * 1000)
    4000
    """
    return STANDARD_TOKEN_COST * tokens_in_calldata(data)


def calldata_cost_floor(data: bytes) -> int:
    """Floor calldata cost: 10 gas per token (10/zero byte, 40/nonzero).

    >>> calldata_cost_floor(b"\\xff" * 1000)
    40000
    >>> calldata_cost_floor(b"\\x00" * 1000)
    10000
    """
    return TOTAL_COST_FLOOR_PER_TOKEN * tokens_in_calldata(data)


def creation_cost(data: bytes) -> int:
    """Contract-creation surcharge: 32000 + 2 gas per 32-byte initcode word.

    >>> creation_cost(b"\\x60\\x60" * 16)  # 32 bytes of initcode = 1 word
    32002
    >>> creation_cost(b"")
    32000
    """
    return G_TXCREATE + INITCODE_WORD_COST * math.ceil(len(data) / 32)


def access_list_cost(addresses: int = 0, storage_keys: int = 0) -> int:
    """EIP-2930 access-list cost: 2400/address + 1900/storage key.

    >>> access_list_cost(1, 2)
    6200
    >>> access_list_cost()
    0
    """
    if addresses < 0 or storage_keys < 0:
        raise ValueError("access-list sizes must be non-negative")
    return (G_ACCESS_LIST_ADDRESS * addresses
            + G_ACCESS_LIST_STORAGE_KEY * storage_keys)


def intrinsic_gas(data: bytes, is_creation: bool = False,
                  access_list_addresses: int = 0,
                  access_list_keys: int = 0) -> int:
    """Intrinsic (pre-execution) gas of a transaction under EIP-7623.

    This is the minimum gas limit a transaction needs *before* any EVM
    execution: ``max(standard, floor)``. A plain transfer costs 21000.

    >>> intrinsic_gas(b"")
    21000
    >>> intrinsic_gas(b"\\xff" * 1000)  # floor binds: 21000 + 10*4000
    61000
    >>> intrinsic_gas(b"\\x00" * 1000)  # floor binds: 21000 + 10*1000
    31000
    """
    tokens = tokens_in_calldata(data)
    standard = (G_TX + STANDARD_TOKEN_COST * tokens
                + (creation_cost(data) if is_creation else 0)
                + access_list_cost(access_list_addresses, access_list_keys))
    floor = G_TX + TOTAL_COST_FLOOR_PER_TOKEN * tokens
    return max(standard, floor)


def gas_used(data: bytes, execution_gas: int = 0, is_creation: bool = False,
             access_list_addresses: int = 0,
             access_list_keys: int = 0) -> int:
    """Total gas used by a transaction under EIP-7623.

    ``execution_gas`` is the gas spent on EVM execution (after refunds).
    The floor only ever raises the price of data-heavy transactions: once
    execution gas exceeds ``6 * tokens`` the standard cost wins and the
    transaction pays the old 4/16 calldata pricing.

    >>> gas_used(b"\\xff" * 1000)  # 1000 nonzero bytes, no execution
    61000
    >>> gas_used(b"\\xff" * 1000, execution_gas=30000)
    67000
    >>> gas_used(b"\\xff" * 1000, execution_gas=24000)  # 6*tokens boundary
    61000
    >>> gas_used(b"")  # plain transfer
    21000
    >>> gas_used(b"\\x60\\x60" * 16, is_creation=True)  # 32B initcode, no exec
    53514
    """
    if execution_gas < 0:
        raise ValueError("execution_gas must be non-negative")
    tokens = tokens_in_calldata(data)
    standard = (G_TX + STANDARD_TOKEN_COST * tokens + execution_gas
                + (creation_cost(data) if is_creation else 0)
                + access_list_cost(access_list_addresses, access_list_keys))
    floor = G_TX + TOTAL_COST_FLOOR_PER_TOKEN * tokens
    return max(standard, floor)


def pre_pectra_gas_used(data: bytes, execution_gas: int = 0,
                        is_creation: bool = False,
                        access_list_addresses: int = 0,
                        access_list_keys: int = 0) -> int:
    """Total gas the same transaction would have used before Pectra.

    >>> pre_pectra_gas_used(b"\\xff" * 1000)
    37000
    >>> pre_pectra_gas_used(b"\\xff" * 1000, execution_gas=30000)
    67000
    """
    if execution_gas < 0:
        raise ValueError("execution_gas must be non-negative")
    return (G_TX + STANDARD_TOKEN_COST * tokens_in_calldata(data)
            + execution_gas
            + (creation_cost(data) if is_creation else 0)
            + access_list_cost(access_list_addresses, access_list_keys))


def floor_binds(data: bytes, execution_gas: int = 0,
                is_creation: bool = False,
                access_list_addresses: int = 0,
                access_list_keys: int = 0) -> bool:
    """True when the EIP-7623 floor raises this transaction's price.

    The floor binds exactly when the non-calldata pre-execution costs plus
    execution gas are below ``6 * tokens``.

    >>> floor_binds(b"\\xff" * 1000)
    True
    >>> floor_binds(b"\\xff" * 1000, execution_gas=30000)
    False
    >>> floor_binds(b"\\xff" * 1000, execution_gas=23999)
    True
    >>> floor_binds(b"")
    False
    """
    tokens = tokens_in_calldata(data)
    other = (execution_gas
             + (creation_cost(data) if is_creation else 0)
             + access_list_cost(access_list_addresses, access_list_keys))
    return other < (TOTAL_COST_FLOOR_PER_TOKEN - STANDARD_TOKEN_COST) * tokens


def floor_threshold_execution(data: bytes, is_creation: bool = False,
                              access_list_addresses: int = 0,
                              access_list_keys: int = 0) -> int:
    """Execution gas at which the floor stops binding for this transaction.

    The floor binds while ``execution + creation + access_list < 6 * tokens``,
    so the threshold is ``6 * tokens - creation_cost - access_list_cost``
    (clamped at 0: with a big creation surcharge the floor may never bind).
    Below the threshold the transaction pays 10/40 per calldata byte; at or
    above it, the old 4/16 pricing applies.

    >>> floor_threshold_execution(b"\\xff" * 1000)
    24000
    >>> floor_threshold_execution(b"\\xff" * 1000, access_list_addresses=1, access_list_keys=2)
    17800
    >>> floor_threshold_execution(b"\\x60\\x60" * 16, is_creation=True)
    0
    >>> gas_used(b"\\xff" * 1000, execution_gas=floor_threshold_execution(b"\\xff" * 1000))
    61000
    """
    tokens = tokens_in_calldata(data)
    other = ((creation_cost(data) if is_creation else 0)
             + access_list_cost(access_list_addresses, access_list_keys))
    return max(0, (TOTAL_COST_FLOOR_PER_TOKEN - STANDARD_TOKEN_COST) * tokens - other)


def classify(data: bytes, execution_gas: int = 0,
             is_creation: bool = False) -> str:
    """Classify a transaction as ``"data-heavy"`` or ``"compute-heavy"``.

    Data-heavy transactions hit the floor and pay 10/40 per calldata byte;
    compute-heavy ones keep the pre-Pectra 4/16 pricing.

    >>> classify(b"\\xff" * 1000)
    'data-heavy'
    >>> classify(b"\\xff" * 1000, execution_gas=30000)
    'compute-heavy'
    >>> classify(b"")
    'compute-heavy'
    """
    return ("data-heavy" if floor_binds(data, execution_gas, is_creation)
            else "compute-heavy")


def effective_cost_per_byte(data: bytes, execution_gas: int = 0) -> float:
    """Gas charged per calldata byte (calldata portion only, excl. 21000).

    A data-heavy transaction pays 10 per zero byte and 40 per nonzero byte;
    a compute-heavy one pays 4 / 16.

    >>> effective_cost_per_byte(b"\\xff" * 1000)
    40.0
    >>> effective_cost_per_byte(b"\\x00" * 1000)
    10.0
    >>> effective_cost_per_byte(b"\\xff" * 1000, execution_gas=30000)
    16.0
    >>> effective_cost_per_byte(b"")
    0.0
    """
    if not data:
        return 0.0
    calldata_gas = gas_used(data, execution_gas) - G_TX - execution_gas
    return calldata_gas / len(data)


def extra_cost_vs_pre_pectra(data: bytes, execution_gas: int = 0,
                             is_creation: bool = False) -> int:
    """Extra gas EIP-7623 adds over the pre-Pectra price (0 if unaffected).

    >>> extra_cost_vs_pre_pectra(b"\\xff" * 1000)
    24000
    >>> extra_cost_vs_pre_pectra(b"\\xff" * 1000, execution_gas=30000)
    0
    >>> extra_cost_vs_pre_pectra(b"")
    0
    """
    return (gas_used(data, execution_gas, is_creation)
            - pre_pectra_gas_used(data, execution_gas, is_creation))


def max_calldata_bytes(gas_limit: int = DEFAULT_BLOCK_GAS_LIMIT,
                       nonzero: bool = True) -> int:
    """Largest calldata (bytes) that fits in *gas_limit* under the floor.

    The floor charges 10 gas per token, so a block of 30M gas holds at most
    (30,000,000 - 21,000) / 40 = 749,475 nonzero bytes (~0.75 MB) versus
    ~7.5 MB pre-Pectra at 4 gas per zero byte.

    >>> max_calldata_bytes()
    749475
    >>> max_calldata_bytes(nonzero=False)
    2997900
    >>> max_calldata_bytes(61000)
    1000
    """
    if gas_limit < G_TX:
        raise ValueError("gas_limit must be at least 21000")
    tokens = (gas_limit - G_TX) // TOTAL_COST_FLOOR_PER_TOKEN
    return tokens // 4 if nonzero else tokens


def demo() -> None:
    """Print a small before/after comparison for a data-heavy transaction."""
    data = b"\xff" * 100_000  # 100 KB of nonzero calldata
    print("EIP-7623 calldata cost — 100 KB nonzero calldata, no execution")
    print(f"  tokens:            {tokens_in_calldata(data):,}")
    print(f"  pre-Pectra gas:    {pre_pectra_gas_used(data):,}")
    print(f"  post-Pectra gas:   {gas_used(data):,} "
          f"(+{extra_cost_vs_pre_pectra(data):,})")
    print(f"  classification:    {classify(data)}")
    print(f"  effective gas/B:   {effective_cost_per_byte(data):.0f}")
    print(f"  max calldata/30M:  {max_calldata_bytes():,} nonzero bytes "
          f"(~{max_calldata_bytes() / 1_000_000:.2f} MB)")
    heavy = b"\xff" * 1000
    print("Same 1,000-byte call with 30,000 gas of execution:")
    print(f"  gas used:          {gas_used(heavy, execution_gas=30_000):,} "
          f"({classify(heavy, execution_gas=30_000)}, floor does not bind)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="EIP-7623 calldata cost simulator (Pectra).")
    parser.add_argument("--demo", action="store_true",
                        help="print a before/after comparison")
    parser.add_argument("--test", action="store_true",
                        help="run the doctests")
    args = parser.parse_args(argv)
    if args.test:
        import doctest
        failures, _ = doctest.testmod(verbose=False)
        print(f"doctests: {'all passing' if failures == 0 else f'{failures} failures'}")
        return 1 if failures else 0
    demo()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
