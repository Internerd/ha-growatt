"""Thin synchronous Modbus TCP client wrapper for Growatt inverters.

Runs on pymodbus's sync ModbusTcpClient; every call is executed in HA's
executor thread pool by the coordinator, never on the event loop.

AI-generated (Claude/Anthropic via Claude Code) under human direction and
review; see /NOTICE.md at the repository root for details.
"""
from __future__ import annotations

import inspect
import logging

import pymodbus
from pymodbus.client import ModbusTcpClient

_LOGGER = logging.getLogger(__name__)


class GrowattModbusError(Exception):
    """Raised when a Modbus operation fails."""


class GrowattModbusClient:
    """Blocking Modbus TCP client for a single inverter."""

    def __init__(self, host: str, port: int, slave_id: int, timeout: int) -> None:
        self._host = host
        self._port = port
        self._slave_id = slave_id
        self._timeout = timeout
        self._client: ModbusTcpClient | None = None
        self._id_kwarg: str | None = None

    def connect(self) -> bool:
        """Open the TCP connection. Safe to call repeatedly."""
        if self._client is not None and self._client.connected:
            return True
        self._client = ModbusTcpClient(host=self._host, port=self._port, timeout=self._timeout)
        return self._client.connect()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def read_input_registers(self, address: int, count: int) -> list[int] | None:
        return self._read(is_holding=False, address=address, count=count)

    def read_holding_registers(self, address: int, count: int) -> list[int] | None:
        return self._read(is_holding=True, address=address, count=count)

    def _reconnect(self) -> bool:
        """Drop the socket and dial again."""
        self.close()
        self._client = None
        return self.connect()

    def _id_kwargs(self, method) -> dict[str, int] | None:
        """Return the device-address keyword this pymodbus version expects.

        pymodbus renamed the keyword twice: ``unit`` (2.x), ``slave``
        (3.0-3.9) and ``device_id`` (3.10+, the only one 3.13 accepts).
        The name is read from the method signature once and cached, so the
        configured ID is always sent. Returns None when no known keyword
        exists - in that case the read/write is refused instead of silently
        falling back to pymodbus's default ID 1, which would address the
        wrong inverter on a shared bus or gateway.
        """
        if self._id_kwarg is None:
            try:
                params = inspect.signature(method).parameters
            except (TypeError, ValueError):
                params = {}
            for name in ("device_id", "slave", "unit"):
                if name in params:
                    self._id_kwarg = name
                    break
            else:
                _LOGGER.error(
                    "Installed pymodbus %s accepts none of device_id/slave/unit; "
                    "cannot address Modbus ID %d",
                    getattr(pymodbus, "__version__", "?"), self._slave_id,
                )
                return None
            _LOGGER.debug("pymodbus %s: addressing Modbus ID %d via '%s'",
                          getattr(pymodbus, "__version__", "?"), self._slave_id, self._id_kwarg)
        return {self._id_kwarg: self._slave_id}

    def _read(self, is_holding: bool, address: int, count: int) -> list[int] | None:
        if not self.connect():
            _LOGGER.debug("Not connected, cannot read %s @ %d", "holding" if is_holding else "input", address)
            return None
        fn = self._client.read_holding_registers if is_holding else self._client.read_input_registers
        id_kwargs = self._id_kwargs(fn)
        if id_kwargs is None:
            return None
        response = fn(address=address, count=count, **id_kwargs)

        if response is None or response.isError():
            _LOGGER.debug("Modbus read error @ %d (count=%d): %s", address, count, response)
            return None
        return list(response.registers)

    def write_register(self, address: int, value: int) -> bool:
        """Write one holding register, retrying once through a fresh socket.

        Gateways and dataloggers that close idle connections used to make
        the first write after a drop fail silently - the control moved in
        the UI and the inverter never heard about it, while reads recovered
        because the next poll simply reconnected. The retry gives writes the
        same second chance.
        """
        for attempt in (1, 2):
            if not self.connect():
                return False

            id_kwargs = self._id_kwargs(self._client.write_register)
            if id_kwargs is None:
                return False
            response = self._client.write_register(address=address, value=value, **id_kwargs)
            if response is not None and not response.isError():
                return True

            if attempt == 1:
                _LOGGER.debug(
                    "Modbus write @ %d = %d failed (%s), reconnecting and retrying",
                    address, value, response,
                )
                if not self._reconnect():
                    _LOGGER.error("Modbus write @ %d = %d failed: reconnect unsuccessful", address, value)
                    return False
            else:
                _LOGGER.error("Modbus write error @ %d = %d: %s", address, value, response)

        return False
