"""
Captura de «lo que suena» en Windows SIN el audio de UltraCam (process loopback).

El loopback normal de una salida graba todo lo que suena en ella, incluida la escucha
(🎧) que manda el mezclador: si el canal «Sistema» captura la misma salida que los
audífonos, la guitarra con efectos entra dos veces en la toma (~50 ms después) y se oye
eco. Windows 10 2004+ (build 19041) permite capturar el audio de todo el sistema
EXCLUYENDO el árbol de procesos de una app (AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
con PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE): se sigue grabando la pista de
acompañamiento, YouTube o el DAW, pero no lo que reproduce UltraCam.

Solo ctypes (sin comtypes): ActivateAudioInterfaceAsync pide un objeto COM que
implemente IActivateAudioInterfaceCompletionHandler; se arma a mano con su vtable.
"""

import sys
import ctypes
import threading
from ctypes import wintypes
from typing import Callable, Optional

S_OK = 0
E_NOINTERFACE = 0x80004002
COINIT_MULTITHREADED = 0x0
VT_BLOB = 65
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE = 1
VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"
WAVE_FORMAT_PCM = 1
MIN_BUILD = 19041
HRESULT = ctypes.c_long


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str) -> "GUID":
        h = s.replace("-", "")
        b = bytes.fromhex(h[16:])
        return cls(int(h[:8], 16), int(h[8:12], 16), int(h[12:16], 16), (ctypes.c_ubyte * 8)(*b))

    def __eq__(self, other):
        return bytes(self) == bytes(other)


IID_IUnknown = GUID.parse("00000000-0000-0000-C000-000000000046")
IID_IAgileObject = GUID.parse("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")
IID_IActivateAudioInterfaceCompletionHandler = GUID.parse("41D949AB-9862-444A-80F6-C261334DA5EB")
IID_IAudioClient = GUID.parse("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
IID_IAudioCaptureClient = GUID.parse("C8ADBD64-E71E-48a0-A4DE-185C395CD317")


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1                     # mmreg.h: 18 bytes, sin relleno
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]


class ACTIVATION_PARAMS(ctypes.Structure):
    """AUDIOCLIENT_ACTIVATION_PARAMS con la rama AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS de la unión."""
    _fields_ = [("ActivationType", ctypes.c_int), ("TargetProcessId", wintypes.DWORD),
                ("ProcessLoopbackMode", ctypes.c_int)]


class BLOB(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.ULONG), ("pBlobData", ctypes.c_void_p)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("blob", BLOB), ("_pad", ctypes.c_void_p)]


def _method(obj: ctypes.c_void_p, index: int, restype, *argtypes):
    """Función número `index` de la vtable del objeto COM `obj` (el primer argumento es `this`)."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    f = proto(vtbl[index])
    return lambda *a: f(obj, *a)


def _release(obj: Optional[ctypes.c_void_p]):
    if obj:
        _method(obj, 2, ctypes.c_ulong)()


# ------------------------------------------------- Objeto COM de respuesta
_QI = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
_ADDREF = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_COMPLETED = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p)


class _HandlerVtbl(ctypes.Structure):
    _fields_ = [("QueryInterface", _QI), ("AddRef", _ADDREF), ("Release", _ADDREF),
                ("ActivateCompleted", _COMPLETED)]


class _HandlerObj(ctypes.Structure):
    _fields_ = [("lpVtbl", ctypes.POINTER(_HandlerVtbl))]


class _CompletionHandler:
    """IActivateAudioInterfaceCompletionHandler + IAgileObject (Windows lo llama desde otro
    hilo). Vive en Python: el contador de referencias es simbólico y la instancia se
    conserva hasta que termina la activación."""

    def __init__(self):
        self.done = threading.Event()
        self.operation: Optional[int] = None

        def qi(this, riid, ppv):
            iid = riid.contents
            if iid == IID_IUnknown or iid == IID_IAgileObject or iid == IID_IActivateAudioInterfaceCompletionHandler:
                ppv[0] = this
                return S_OK
            ppv[0] = None
            return ctypes.c_long(E_NOINTERFACE).value

        def completed(this, op):
            self.operation = op
            self.done.set()
            return S_OK

        self._vtbl = _HandlerVtbl(_QI(qi), _ADDREF(lambda this: 1), _ADDREF(lambda this: 1), _COMPLETED(completed))
        self._obj = _HandlerObj(ctypes.pointer(self._vtbl))
        self.ptr = ctypes.cast(ctypes.pointer(self._obj), ctypes.c_void_p)


# --------------------------------------------------------------- API pública
def supported() -> bool:
    """Windows 10 2004 (build 19041) o posterior."""
    if sys.platform != "win32":
        return False
    try:
        return sys.getwindowsversion().build >= MIN_BUILD
    except Exception:
        return False


class ProcessLoopbackStream:
    """Captura todo lo que suena en Windows menos el árbol de procesos `exclude_pid`, como
    PCM int16 estéreo a `rate` Hz. Llama a `callback(bytes)` desde su propio hilo.
    Expone stop_stream()/close() como los streams de PyAudioWPatch."""

    def __init__(self, exclude_pid: int, rate: int, callback: Callable[[bytes], None]):
        self.exclude_pid = int(exclude_pid)
        self.rate = int(rate)
        self.callback = callback
        self.channels = 2
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: Optional[str] = None
        self._thread: Optional[threading.Thread] = None

    def start_stream(self, timeout: float = 5.0):
        self._thread = threading.Thread(target=self._run, daemon=True, name="UltraCamProcLoopback")
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            raise RuntimeError("la captura sin UltraCam no respondió")
        if self._error:
            raise RuntimeError(self._error)

    def stop_stream(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def close(self):
        self.stop_stream()

    # ------------------------------------------------------------ hilo
    def _fail(self, msg: str):
        self._error = msg
        self._ready.set()

    def _run(self):
        ole32 = ctypes.WinDLL("ole32")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        client = capture = event = None
        try:
            try:
                mmdev = ctypes.WinDLL("Mmdevapi")
                activate = mmdev.ActivateAudioInterfaceAsync
            except (OSError, AttributeError):
                return self._fail("Windows no ofrece captura por proceso")
            activate.restype = HRESULT
            activate.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT),
                                 ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            params = ACTIVATION_PARAMS(AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, self.exclude_pid,
                                       PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE)
            pv = PROPVARIANT()
            pv.vt = VT_BLOB
            pv.blob.cbSize = ctypes.sizeof(params)
            pv.blob.pBlobData = ctypes.cast(ctypes.pointer(params), ctypes.c_void_p)
            handler = _CompletionHandler()
            op = ctypes.c_void_p()
            hr = activate(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, ctypes.byref(IID_IAudioClient),
                          ctypes.byref(pv), handler.ptr, ctypes.byref(op))
            if hr < 0:
                return self._fail(f"ActivateAudioInterfaceAsync falló (0x{hr & 0xFFFFFFFF:08X})")
            if not handler.done.wait(5.0):
                _release(op)
                return self._fail("la activación de la captura no terminó")
            act_hr = HRESULT()
            unk = ctypes.c_void_p()
            hr = _method(op, 3, HRESULT, ctypes.POINTER(HRESULT), ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(act_hr), ctypes.byref(unk))
            _release(op)
            if hr < 0 or act_hr.value < 0 or not unk:
                code = act_hr.value if hr >= 0 else hr
                return self._fail(f"no se pudo activar la captura (0x{code & 0xFFFFFFFF:08X})")
            client = unk          # GetActivateResult ya devuelve la interfaz pedida (IAudioClient)

            fmt = WAVEFORMATEX(WAVE_FORMAT_PCM, self.channels, self.rate, self.rate * self.channels * 2,
                               self.channels * 2, 16, 0)
            flags = (AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK
                     | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY)
            hr = _method(client, 3, HRESULT, ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                         ctypes.POINTER(WAVEFORMATEX), ctypes.c_void_p)(
                AUDCLNT_SHAREMODE_SHARED, flags, 200000, 0, ctypes.byref(fmt), None)   # búfer de 20 ms
            if hr < 0:
                return self._fail(f"IAudioClient::Initialize falló (0x{hr & 0xFFFFFFFF:08X})")
            event = k32.CreateEventW(None, False, False, None)
            hr = _method(client, 13, HRESULT, wintypes.HANDLE)(event)
            if hr < 0:
                return self._fail(f"SetEventHandle falló (0x{hr & 0xFFFFFFFF:08X})")
            cap = ctypes.c_void_p()
            hr = _method(client, 14, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(cap))
            if hr < 0 or not cap:
                return self._fail(f"GetService(IAudioCaptureClient) falló (0x{hr & 0xFFFFFFFF:08X})")
            capture = cap
            hr = _method(client, 10, HRESULT)()
            if hr < 0:
                return self._fail(f"IAudioClient::Start falló (0x{hr & 0xFFFFFFFF:08X})")
            self._ready.set()
            self._loop(capture, event, k32)
            _method(client, 11, HRESULT)()
        except Exception as e:
            if not self._ready.is_set():
                self._fail(str(e))
        finally:
            _release(capture)
            _release(client)
            if event:
                k32.CloseHandle(event)
            ole32.CoUninitialize()

    def _loop(self, capture, event, k32):
        get_buffer = _method(capture, 3, HRESULT, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p)
        release_buffer = _method(capture, 4, HRESULT, ctypes.c_uint32)
        next_packet = _method(capture, 5, HRESULT, ctypes.POINTER(ctypes.c_uint32))
        data = ctypes.c_void_p()
        frames = ctypes.c_uint32()
        bflags = wintypes.DWORD()
        size = ctypes.c_uint32()
        frame_bytes = self.channels * 2
        while not self._stop.is_set():
            k32.WaitForSingleObject(event, 100)
            while not self._stop.is_set():
                if next_packet(ctypes.byref(size)) < 0 or size.value == 0:
                    break
                if get_buffer(ctypes.byref(data), ctypes.byref(frames), ctypes.byref(bflags), None, None) < 0:
                    break
                n = frames.value * frame_bytes
                if bflags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data:
                    raw = bytes(n)
                else:
                    raw = ctypes.string_at(data, n)
                release_buffer(frames.value)
                try:
                    self.callback(raw)
                except Exception:
                    pass
