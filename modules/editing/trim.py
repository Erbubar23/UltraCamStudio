"""
UltraCam Studio - Recortar un clip sin perder calidad.

El video y el audio se copian tal cual (ffmpeg «-c copy»): no se vuelve a codificar nada,
así que la calidad es idéntica al original y guardar tarda segundos.

La condición de copiar es que el clip empiece en un cuadro clave (un cuadro completo; los
demás solo guardan lo que cambió). Por eso el inicio se ajusta al cuadro clave anterior al
elegido (en las tomas del teléfono hay uno cada ~2 s). El final sí puede caer en cualquier
cuadro.

Probado con ffmpeg 8: «-ss» antes de «-i» en el tiempo exacto de un cuadro clave busca el
anterior (el redondeo deja el pedido un pelo antes), así que se pide unos milisegundos
después (SEEK_EPS, menos que un cuadro a 120 fps). La duración («-t») se mide desde ese
punto: el final queda donde se eligió.
"""

import os
import re
from bisect import bisect_right
from typing import Callable, List, Optional

SEEK_EPS = 0.004                 # s: después del cuadro clave, menos que un cuadro a 120 fps
MIN_CLIP_S = 0.5                 # recorte más corto que se permite

# Contenedor de salida según la extensión del original (lo demás sale como MP4)
FORMATS = {".mp4": "mp4", ".m4v": "mp4", ".mov": "mov", ".mkv": "matroska"}


def parse_keyframes(framecrc: str) -> List[float]:
    """Tiempos (s) de los cuadros clave a partir de la salida de «ffmpeg -f framecrc» del video.
    Cada paquete es «flujo, dts, pts, duración, tamaño, crc[, F=0x..]»; framecrc solo escribe
    F= cuando las marcas no son «cuadro clave», así que es clave si no la trae o trae el bit 1."""
    num, den = 1, 1
    out = set()
    for line in framecrc.splitlines():
        line = line.strip()
        if line.startswith("#tb 0:"):
            m = re.search(r"(\d+)\s*/\s*(\d+)", line)
            if m:
                num, den = int(m.group(1)), int(m.group(2))
            continue
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6 or parts[0] != "0":
            continue
        flags = next((p for p in parts[6:] if p.startswith("F=")), None)
        if flags is not None:
            try:
                if not int(flags[2:], 16) & 1:
                    continue
            except ValueError:
                continue
        ts = parts[2] if parts[2].lstrip("-").isdigit() else parts[1]
        if ts.lstrip("-").isdigit():
            out.add(round(int(ts) * num / den, 6))
    return sorted(out)


def keyframes_command(ffmpeg: str, src: str) -> List[str]:
    """Lista los paquetes del video sin decodificarlo (~1 s por cada GB)."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-c", "copy",
            "-f", "framecrc", "-"]


def snap_start(keyframes: List[float], at: float) -> float:
    """El cuadro clave en el que puede empezar un recorte pedido en `at` (el último antes)."""
    if not keyframes:
        return 0.0
    i = bisect_right(keyframes, at + 1e-6) - 1
    return keyframes[max(i, 0)]


def step_keyframe(keyframes: List[float], current: float, direction: int) -> float:
    """El cuadro clave anterior (-1) o siguiente (+1) a `current`."""
    if not keyframes:
        return current
    if direction > 0:
        i = bisect_right(keyframes, current + 1e-6)
        return keyframes[min(i, len(keyframes) - 1)]
    i = bisect_right(keyframes, current - 1e-6) - 1
    return keyframes[max(i, 0)]


def typical_gap(keyframes: List[float]) -> Optional[float]:
    """Cada cuánto hay un cuadro clave (la mediana), para explicárselo al usuario."""
    gaps = sorted(b - a for a, b in zip(keyframes, keyframes[1:]) if b > a)
    return gaps[len(gaps) // 2] if gaps else None


def output_path(src: str, exists: Callable[[str], bool] = os.path.exists) -> str:
    """«Toma.mp4» → «Toma_recorte.mp4» (o «_recorte2», «_recorte3»… si ya existe). El original
    nunca se toca."""
    base, ext = os.path.splitext(src)
    ext = ext if ext.lower() in FORMATS else ".mp4"
    n = 1
    while True:
        cand = f"{base}_recorte{'' if n == 1 else n}{ext}"
        if not exists(cand) and not exists(cand + ".part"):
            return cand
        n += 1


def audio_titles(ffmpeg_info: str) -> List[Optional[str]]:
    """Nombre de cada pista de audio («Mezcla Master», «Guitarra»…) según «ffmpeg -i». En MP4
    el nombre se lee como «name» y al copiar se perdería: hay que volver a escribirlo."""
    titles: List[Optional[str]] = []
    in_audio = False
    for line in ffmpeg_info.splitlines():
        if "Stream #" in line:
            in_audio = ": Audio:" in line
            if in_audio:
                titles.append(None)
            continue
        m = re.match(r"\s+(title|name)\s*:\s*(.+)$", line)
        if in_audio and m and titles[-1] is None:
            titles[-1] = m.group(2).strip()
    return titles


def trim_command(ffmpeg: str, src: str, start: float, end: float, dst: str,
                 titles: Optional[List[Optional[str]]] = None) -> List[str]:
    """Copia de `start` (un cuadro clave) a `end` en `dst`, sin volver a codificar.
    Video y todas las pistas de audio (la mezcla y cada canal), con sus nombres."""
    cmd = [ffmpeg, "-hide_banner", "-y"]
    ss = start + SEEK_EPS if start > SEEK_EPS else 0.0
    if ss:
        cmd += ["-ss", f"{ss:.3f}"]
    cmd += ["-i", src, "-t", f"{max(end - ss, MIN_CLIP_S):.3f}",
            "-map", "0:v", "-map", "0:a?", "-c", "copy", "-map_metadata", "0",
            # Todas las pistas empiezan en 0 y conservan su desfase entre ellas (la sincronía)
            "-avoid_negative_ts", "make_zero"]
    for i, title in enumerate(titles or []):
        if title:
            cmd += [f"-metadata:s:a:{i}", f"title={title}"]
    cmd += ["-f", FORMATS.get(os.path.splitext(dst)[1].lower(), "mp4"), dst]
    return cmd


def frame_command(ffmpeg: str, src: str, at: float, height: int = 360) -> List[str]:
    """Un cuadro en `at` como PNG por la salida estándar (para la vista previa)."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{max(at, 0.0):.3f}", "-i", src,
            "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale=-2:{int(height)}", "-an", "-sn",
            "-f", "image2pipe", "-c:v", "png", "pipe:1"]


def fmt_time(seconds: Optional[float], tenths: bool = True) -> str:
    """«0:07.4», «12:03.0», «1:02:03.5»."""
    s = max(float(seconds or 0.0), 0.0)
    if tenths:
        s = round(s, 1)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    sec_txt = f"{sec:04.1f}" if tenths else f"{int(sec):02d}"
    return f"{int(h)}:{int(m):02d}:{sec_txt}" if h else f"{int(m)}:{sec_txt}"
