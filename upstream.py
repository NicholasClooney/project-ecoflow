"""Load only hash-pinned pure codecs from an operator-provided checkout.

Package initializers, Connection lifecycle, DeviceBase, diagnostics and protobuf
are never imported. load_codecs excludes keydata. The explicitly selected session
loader references the operator's external table and one isolated derivation method.
"""

import ast
import hashlib
import struct
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

UPSTREAM_COMMIT = "fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1"
MODULE_HASHES = {
    "crc": "8cd767b474396d0d2641a0d0bcbf2a2c036df73d79c56dad77e4320508e73ebd",
    "packet": "348dc5d145e484a10197efc16c174393520ccaa3908015148b6d885b16b7da21",
    "encpacket": "b19a80f491697d7554cae37743dd518406dff0fed10e0b046a0460b264a8e612",
    "encryption": "63d8c236d15f3eeaa4d7ecb1be675bd2a22351c51d47cd1fd0b195a94489d502",
    "frame_assembler": "1b234ad78a6931ca92529b8167249892dbf0106f831713ff13721a9768d0ab13",
}
SESSION_HASHES = {
    "connection": "2f2a38dca0cdf4a48948e0079fd7ea98dff00dad6596aaea904f88d5798dd61d",
    "keydata": "a3539e9efccedc0ec0960858a9c1416813b732bc8656518345846b93e30c7b7d",
}


def load_codecs(checkout):
    if sys.version_info < (3, 13):
        raise ValueError("The pinned optional upstream codecs require Python 3.13+")
    root = Path(checkout) / "custom_components" / "ef_ble" / "eflib"
    sources = {}
    for name, expected in MODULE_HASHES.items():
        source = (root / f"{name}.py").read_bytes()
        if hashlib.sha256(source).hexdigest() != expected:
            raise ValueError(f"Upstream codec {name} differs from pinned commit {UPSTREAM_COMMIT}")
        sources[name] = source

    # An empty package search path prevents imports from traversing an unchecked
    # checkout. Execute the exact bytes checked above, not a second filesystem read.
    namespace = "_ecoflow_reviewed_codecs"
    package = ModuleType(namespace)
    package.__path__ = []
    sys.modules[namespace] = package
    modules = {}
    try:
        for name, source in sources.items():
            qualified = f"{namespace}.{name}"
            module = ModuleType(qualified)
            module.__package__ = namespace
            module.__file__ = str(root / f"{name}.py")
            sys.modules[qualified] = module
            exec(compile(source, module.__file__, "exec"), module.__dict__)
            modules[name] = module
    finally:
        # The codec objects retain their globals; avoid polluting later imports.
        for name in MODULE_HASHES:
            sys.modules.pop(f"{namespace}.{name}", None)
        sys.modules.pop(namespace, None)
    return SimpleNamespace(encode=modules["frame_assembler"].SimplePacketAssembler.encode,
                           crc16=modules["crc"].crc16, crc8=modules["crc"].crc8,
                           Packet=modules["packet"].Packet,
                           encryption=modules["encryption"].Type7Encryption,
                           assembler=modules["frame_assembler"].EncPacketAssembler)


def load_session_primitives(checkout):
    """Reference the operator's pinned table and one algorithm, never copy either.

    Compile only _gen_session_key from the verified Connection AST. No imports,
    decorators or other methods from Connection are executed. No HA lifecycle,
    diagnostics, network authentication, time commands or automatic ACKs load.
    """
    root = Path(checkout) / "custom_components" / "ef_ble" / "eflib"
    sources = {}
    for name, expected in SESSION_HASHES.items():
        source = (root / f"{name}.py").read_bytes()
        if hashlib.sha256(source).hexdigest() != expected:
            raise ValueError("Session source differs from the pinned upstream")
        sources[name] = source
    codecs = load_codecs(checkout)
    table = ModuleType("_ecoflow_private_external_table")
    exec(compile(sources["keydata"], str(root / "keydata.py"), "exec"), table.__dict__)
    tree = ast.parse(sources["connection"])
    connection = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Connection")
    method = next(node for node in connection.body if isinstance(node, ast.AsyncFunctionDef)
                  and node.name == "_gen_session_key")
    if method.decorator_list:
        raise ValueError("Unexpected session-key decorator")
    isolated = ast.Module(body=[method], type_ignores=[])
    scope = {"hashlib": hashlib, "struct": struct, "keydata": table}
    exec(compile(isolated, str(root / "connection.py"), "exec"), scope)

    async def derive(seed, srand):
        if len(seed) != 2 or len(srand) != 16:
            raise ValueError("Unreviewed session-key input layout")
        result = await scope["_gen_session_key"](None, seed, srand)
        if len(result) != 16:
            raise ValueError("Unexpected session-key size")
        return result
    codecs.derive = derive
    return codecs
