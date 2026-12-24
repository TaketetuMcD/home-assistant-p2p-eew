"""Render only the two public-domain excerpts in P2P EEW. No samples, sound fonts or runtime DSP.

Run with Python 3.11+ from any directory. Westminster and Fifth use short
public-domain themes. See SOUNDS.md for the sources and licensing.
"""

import sys
import wave
from array import array
from collections.abc import Callable
from math import exp, pi, sin, tanh, tau
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "custom_components/p2p_eew/sounds"
RATE = 44100
# Each score row holds onset (seconds), MIDI note, length (seconds), gain.
Note = tuple[float, int, float, float]
Voice = Callable[[float, float, float], float]


def bell(t: float, phase: float, length: float) -> float:
    """Tubular bell partials with a lingering hum below the strike tone."""
    hum = 0.32 * sin(0.5 * phase) + 0.18 * sin(0.504 * phase)
    prime = sin(phase) + 0.41 * sin(2.003 * phase)
    attack = 0.31 * sin(3.01 * phase) + 0.16 * sin(4.18 * phase)
    return exp(-3.2 * t / length) * (hum + prime + exp(-8 * t) * attack)


def brass(t: float, phase: float, length: float) -> float:
    """Octave horn section with articulation and a gentle crescendo."""
    p = phase + 0.09 * sin(31 * t) - 0.45 * exp(-70 * t)
    tone = sin(p) + 0.65 * sin(1.997 * p) + 0.32 * sin(3 * p)
    edge = sin(4.005 * p) + 0.46 * sin(5 * p)
    envelope = min(1, t / 0.016, (length - t) / 0.062)
    return (
        envelope
        * (0.83 + 0.17 * t / length)
        * (tone + (0.14 + 0.21 * exp(-15 * t)) * edge)
    )


def render(
    name: str,
    voice: Voice,
    phrase: list[Note],
    peak: float,
) -> None:
    duration = max(s + d for s, _, d, _ in phrase)
    mix = [0.0] * round((duration + 0.28) * RATE)
    for start, pitch, length, gain in phrase:
        offset = round(start * RATE)
        omega = tau * 440 * 2 ** ((pitch - 69) / 12)
        for i in range(round(length * RATE)):
            t = i / RATE
            # Raised cosine fades keep the transients free of clicks.
            ramp = min(1, t / 0.005, (length - t) / 0.04)
            envelope = sin(0.5 * pi * ramp) ** 2
            mix[offset + i] += gain * envelope * voice(t, omega * t, length)

    # Diffuse mono reflections. Keep the direct sound clear on small speakers.
    for delay, level in ((0.031, 0.12), (0.053, 0.09), (0.079, -0.07), (0.109, 0.05)):
        lag = round(delay * RATE)
        for i in range(len(mix) - 1, lag - 1, -1):
            mix[i] += level * mix[i - lag]
    samples = [tanh(0.90 * s) for s in mix]
    factor = peak * 32767 / max(map(abs, samples))
    pcm = array("h", (round(s * factor) for s in samples))
    if sys.byteorder == "big":
        pcm.byteswap()
    with wave.open(str(OUTPUT / f"{name}.wav"), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(pcm.tobytes())


def main() -> None:
    OUTPUT.mkdir(exist_ok=True)
    # Cambridge Quarters (1793), half-hour changes 2 and 3, one octave up.
    render(
        "westminster",
        bell,
        [
            (beat * 0.43, pitch, 1.65, 1)
            for beat, pitch in zip(
                (0, 1, 2, 3, 5, 6, 7, 8), (76, 80, 78, 71, 76, 78, 80, 76), strict=True
            )
        ],
        peak=0.38,
    )
    # Beethoven, Symphony No. 5, Op. 67, opening two phrases.
    render(
        "fifth",
        brass,
        [
            (onset + i * 0.185, pitch + octave, sustain if i == 3 else 0.166, gain)
            for onset, sustain, notes in (
                (0, 0.98, (67, 67, 67, 63)),
                (1.76, 1.26, (65, 65, 65, 62)),
            )
            for i, pitch in enumerate(notes)
            for octave, gain in ((0, 0.78), (-12, 0.52))
        ],
        peak=0.34,
    )


if __name__ == "__main__":
    main()
