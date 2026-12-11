"""Pruebas del módulo Edición: cuadros clave, dónde puede empezar un recorte, nombre del archivo
nuevo y un recorte real con ffmpeg (sin recomprimir, sincronía y pistas intactas)."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FFMPEG = os.path.join(ROOT, "build", "vendor", "ffmpeg", "ffmpeg.exe")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

FRAMECRC = """#extradata 0:      109, 0x3e1819ff
#tb 0: 1/16000
#media_type 0: video
0,          0,          0,     1072,     1139, 0x841a109e
0,       1072,       1072,      528,      122, 0xaaaf0dee, F=0x0
0,      32528,      32528,      544,   396882, 0xef7d61d6
0,      33072,      33072,      544,    82726, 0x0403f0e5, F=0x0
0,      64528,      64528,      544,   514422, 0xd4272b1c, F=0x1
"""


class TestKeyframes(unittest.TestCase):
    def test_parse_framecrc(self):
        from modules.editing.trim import parse_keyframes
        self.assertEqual(parse_keyframes(FRAMECRC), [0.0, 2.033, 4.033])

    def test_snap_and_step(self):
        from modules.editing.trim import snap_start, step_keyframe, typical_gap
        kfs = [0.0, 2.0, 4.0, 6.0]
        self.assertEqual(snap_start(kfs, 3.9), 2.0)          # el clave anterior: así se copia sin pérdida
        self.assertEqual(snap_start(kfs, 4.0), 4.0)
        self.assertEqual(snap_start(kfs, 99), 6.0)
        self.assertEqual(snap_start([], 3.0), 0.0)
        self.assertEqual(step_keyframe(kfs, 2.0, +1), 4.0)
        self.assertEqual(step_keyframe(kfs, 2.0, -1), 0.0)
        self.assertEqual(step_keyframe(kfs, 6.0, +1), 6.0)    # no se pasa del último
        self.assertEqual(typical_gap(kfs), 2.0)
        self.assertIsNone(typical_gap([0.0]))

    def test_output_never_overwrites(self):
        from modules.editing.trim import output_path
        taken = {r"C:\v\Toma_recorte.mp4", r"C:\v\Toma_recorte2.mp4.part"}
        self.assertEqual(output_path(r"C:\v\Toma.mp4", taken.__contains__), r"C:\v\Toma_recorte3.mp4")
        self.assertEqual(output_path(r"C:\v\clip.avi", lambda p: False), r"C:\v\clip_recorte.mp4")

    def test_command_copies_from_just_after_the_keyframe(self):
        from modules.editing.trim import trim_command, SEEK_EPS
        cmd = trim_command("ffmpeg", "in.mp4", 4.0, 10.0, "out.mp4.part")
        self.assertEqual(cmd[cmd.index("-ss") + 1], f"{4.0 + SEEK_EPS:.3f}")
        self.assertEqual(float(cmd[cmd.index("-t") + 1]), round(10.0 - 4.0 - SEEK_EPS, 3))
        self.assertIn("copy", cmd)
        self.assertEqual(cmd[cmd.index("-f") + 1], "mp4")
        self.assertNotIn("-ss", trim_command("ffmpeg", "in.mp4", 0.0, 5.0, "o.mp4"))

    def test_fmt_time(self):
        from modules.editing.trim import fmt_time
        self.assertEqual(fmt_time(7.44), "0:07.4")
        self.assertEqual(fmt_time(59.96), "1:00.0")
        self.assertEqual(fmt_time(3723.5), "1:02:03.5")


@unittest.skipUnless(os.path.isfile(FFMPEG), "sin ffmpeg empaquetado")
class TestRealTrim(unittest.TestCase):
    """Clip de 10 s a 30 fps con un cuadro clave cada 2 s y dos pistas de audio."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.src = os.path.join(cls.tmp, "Toma.mp4")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=10",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                        "-f", "lavfi", "-i", "sine=frequency=880:duration=10",
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-g", "60", "-bf", "0",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-metadata:s:a:1", "title=Guitarra", cls.src],
                       check=True, creationflags=NO_WINDOW)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, cmd):
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)

    def test_trim_is_lossless_and_keeps_tracks(self):
        from modules.editing import trim
        kfs = trim.parse_keyframes(self._run(trim.keyframes_command(FFMPEG, self.src)).stdout)
        self.assertEqual(kfs, [0.0, 2.0, 4.0, 6.0, 8.0])
        start = trim.snap_start(kfs, 4.7)                     # pidió 4,7 s: empieza en el clave de 4 s
        self.assertEqual(start, 4.0)
        dst = trim.output_path(self.src)
        titles = trim.audio_titles(self._run([FFMPEG, "-hide_banner", "-i", self.src]).stderr)
        self.assertEqual(titles, [None, "Guitarra"])
        res = self._run(trim.trim_command(FFMPEG, self.src, start, 7.5, dst, titles))
        self.assertEqual(res.returncode, 0, res.stderr[-500:])
        info = self._run([FFMPEG, "-hide_banner", "-i", dst]).stderr
        dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
        self.assertAlmostEqual(float(dur.group(3)), 3.5, delta=0.1)        # de 4,0 a 7,5
        self.assertEqual(info.count("Audio:"), 2)                           # la mezcla y cada canal
        self.assertIn("Guitarra", info)
        # El primer cuadro es exactamente el de 4,0 s del original (copiado, no recodificado)
        def frame_md5(path, ss):
            out = self._run([FFMPEG, "-hide_banner", "-loglevel", "error"] + (["-ss", ss] if ss else []) +
                            ["-i", path, "-map", "0:v:0", "-frames:v", "1", "-f", "md5", "-"]).stdout
            return out.strip()
        self.assertEqual(frame_md5(dst, None), frame_md5(self.src, "4.0"))
