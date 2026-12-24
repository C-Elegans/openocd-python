"""IR/DR scan and TCK run-test operations."""

from __future__ import annotations

from openocd.connection.base import Connection
from openocd.errors import JTAGError


async def irscan(conn: Connection, tap: str, instruction: int) -> int:
    """Shift an instruction into the TAP instruction register.

    Returns the value shifted out of the IR during the operation.
    """
    cmd = f"irscan {tap} 0x{instruction:x}"
    print(cmd)
    resp = await conn.send(cmd)
    _check_error(resp, "irscan")
    # OpenOCD returns the shifted-out value as a hex string
    cleaned = resp.strip()
    if not cleaned:
        return 0
    try:
        return int(cleaned, 16)
    except ValueError:
        return 0


async def drscan(conn: Connection, tap: str, bits: int, value: int) -> int:
    """Shift data through the TAP data register.

    Args:
        tap: TAP name (e.g. ``stm32f1x.cpu``).
        bits: Number of bits to shift.
        value: Value to shift in.

    Returns the value shifted out of the DR.
    """
    cmd_chunks = []
    bit_widths = []
    while True:
        bit_width = min(32, bits)
        value_chunk = value & 0xffffffff
        cmd_chunks.extend([str(bit_width), f"0x{value_chunk:x}"])
        bit_widths.append(bit_width)
        if bits <= 32:
            break
        bits -= 32
        value >>= 32

    cmd = f"drscan {tap} " + " ".join(cmd_chunks)
    print(cmd)
    resp = await conn.send(cmd)
    print(f"drscan response: {resp}")
    _check_error(resp, "drscan")
    cleaned = resp.strip()
    if not cleaned:
        return 0
    try:
        resp_chunks = cleaned.split(" ")
        result = 0
        shift = 0
        for (chunk, width) in zip(resp_chunks, bit_widths):
            result |= int(chunk, 16) << shift
            shift += width
            
        return result
    except ValueError:
        return 0


async def runtest(conn: Connection, cycles: int) -> None:
    """Execute *cycles* TCK clocks in the Run-Test/Idle state."""
    if cycles < 0:
        raise JTAGError(f"runtest cycles must be non-negative, got {cycles}")
    resp = await conn.send(f"runtest {cycles}")
    _check_error(resp, "runtest")


def _check_error(response: str, command: str) -> None:
    """Raise JTAGError if OpenOCD reported an error."""
    if "error" in response.lower():
        raise JTAGError(f"{command} failed: {response.strip()}")
