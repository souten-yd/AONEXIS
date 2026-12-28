"""Mac の温度とファンの回転数を、本体のセンサーの部品（AppleSMC）から読む。

読むだけで、書き込みの命令は持たない。管理者の権限も追加の道具も要らない。値の名前は 4 文字で、先頭が場所を表す。
Tp は高性能コア、Te は省電力コア、Tg は GPU（2026-12-27 に Mac mini の M6 で、CPU と GPU へ別々に負荷をかけて確かめた）。
F0Ac はファン 0 の今の回転数。Apple が公開している窓口ではないので、読めなければ値なしにして、監視のほかの所は止めない。
"""
from __future__ import annotations

import ctypes
import struct
import threading

CPU = (b"Tp", b"Te")
GPU = (b"Tg",)
_USUAL = (5.0, 130.0)          # 眠っているコアは 0 や負の値を返す
_CALL, _READ, _KEY_AT, _INFO = 2, 5, 8, 9


class _Info(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("type", ctypes.c_uint32), ("attributes", ctypes.c_uint8)]


class _Request(ctypes.Structure):
    _fields_ = [("key", ctypes.c_uint32), ("version", ctypes.c_uint16 * 4), ("limits", ctypes.c_uint32 * 4), ("info", _Info),
                ("result", ctypes.c_uint8), ("status", ctypes.c_uint8), ("command", ctypes.c_uint8), ("index", ctypes.c_uint32),
                ("bytes", ctypes.c_uint8 * 32)]


class _Port:
    """AppleSMC への 1 本の口。開けないとき・答えないときは OSError。"""

    def __init__(self) -> None:
        self._kit = kit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        kit.IOServiceMatching.restype = ctypes.c_void_p
        kit.IOServiceGetMatchingService.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        kit.IOServiceGetMatchingService.restype = ctypes.c_uint32
        service = kit.IOServiceGetMatchingService(0, kit.IOServiceMatching(b"AppleSMC"))
        if not service:
            raise OSError("AppleSMC がありません")
        self._port = ctypes.c_uint32()
        failed = kit.IOServiceOpen(service, ctypes.c_uint32.in_dll(ctypes.CDLL(None), "mach_task_self_"), 0, ctypes.byref(self._port))
        kit.IOObjectRelease(service)
        if failed:
            raise OSError("AppleSMC を開けません")

    def ask(self, command: int, key: bytes = b"", *, index: int = 0, size: int = 0) -> _Request:
        sent, got, length = _Request(command=command, key=int.from_bytes(key, "big"), index=index), _Request(), ctypes.c_size_t(ctypes.sizeof(_Request))
        sent.info.size = size
        if self._kit.IOConnectCallStructMethod(self._port, _CALL, ctypes.byref(sent), length, ctypes.byref(got), ctypes.byref(length)) or got.result:
            raise OSError(f"AppleSMC が答えません（{key.decode('ascii', 'replace') or index}）")
        return got

    def close(self) -> None:
        self._kit.IOServiceClose(self._port)


class Sensors:
    """温度の場所の一覧は最初の 1 回だけ作り、あとは値だけを読む（1 つ 0.1 ミリ秒ほど）。"""

    def __init__(self, opener=_Port) -> None:
        self._opener, self._lock, self._port, self._heat, self._fans = opener, threading.Lock(), None, (), 0

    def _open(self) -> None:
        port = self._opener()
        try:
            names = (port.ask(_KEY_AT, index=i).key.to_bytes(4, "big") for i in range(int.from_bytes(bytes(port.ask(_READ, b"#KEY", size=4).bytes[:4]), "big")))
            self._heat = tuple(name for name in names if name[:2] in CPU + GPU and self._is_float(port, name))
            self._fans = port.ask(_READ, b"FNum", size=1).bytes[0]
        except OSError:
            port.close()
            raise
        self._port = port

    @staticmethod
    def _is_float(port, name: bytes) -> bool:
        info = port.ask(_INFO, name).info
        return info.size == 4 and info.type == int.from_bytes(b"flt ", "big")

    def _values(self, pick) -> list[float]:
        with self._lock:
            try:
                if self._port is None:
                    self._open()
                return [struct.unpack("<f", bytes(self._port.ask(_READ, name, size=4).bytes[:4]))[0] for name in pick()]
            except (OSError, AttributeError, ValueError):
                if self._port is not None:          # 次の回に開き直す
                    self._port.close()
                    self._port = None
                return []

    def hottest(self, places: tuple[bytes, ...]) -> float | None:
        """その場所のセンサーで、一番熱い所の温度（°C）。"""
        usual = [value for value in self._values(lambda: [n for n in self._heat if n[:2] in places]) if _USUAL[0] < value < _USUAL[1]]
        return round(max(usual), 1) if usual else None

    def fan_rpm(self) -> int | None:
        """一番速く回っているファンの回転数。ファンの無い Mac では None。"""
        speeds = self._values(lambda: [b"F%dAc" % number for number in range(self._fans)])
        return round(max(speeds)) if speeds else None


sensors = Sensors()
