"""Synthetic DisplayProperty payloads; no captured/private device data."""

import struct


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def numeric(field, value):
    return varint((field << 3) | 5) + struct.pack('<f', value)


def message(field, payload):
    return varint((field << 3) | 2) + varint(len(payload)) + payload
