#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trilha ORIGINAL para o story "Domingo com Sushi" -- estilo "koto alegre".

Escala yo em Re (Re Mi Sol La Si), ~126 BPM (tempo = 0,475 s, compasso = 1,9 s).
Grade: introducao 0-1,7 s; tempos fortes em 1,7 / 3,6 / 5,5 / 7,4 / 9,3 / 11,2 /
13,1 s; acorde final em 15,0 s; fim exato em 16,9 s.

Instrumentos (todos sintetizados aqui, so com numpy):
  koto 1 (melodia), koto grave (baixo), koto 2 / shamisen (acordes no contratempo),
  taiko leve, bloco de madeira, shakuhachi suave.
As cordas usam sintese modal (equivalente a Karplus-Strong com dedilhado ideal):
os harmonicos agudos decaem em dezenas de ms, sem zumbido metalico.
A melodia e toda original (composta aqui, nota por nota, na escala yo).

Uso:  python3 -I compor.py            -> grava trilha.wav e imprime um relatorio JSON
      python3 -I compor.py --medir    -> tambem mede com ffprobe/ffmpeg (ebur128)
"""
import json
import math
import os
import subprocess
import sys
import wave

import numpy as np

# ----------------------------------------------------------------------------
# Constantes
# ----------------------------------------------------------------------------
SR = 48000
DUR = 16.9
NS = int(round(SR * DUR))          # 811200 amostras
BEAT = 0.475
BAR = 1.9
T0 = 1.7                           # primeiro tempo forte
CENAS = [3.6, 5.5, 7.4, 9.3, 11.2, 13.1]
T_FINAL = 15.0
ALVO_LUFS = -16.0
TETO_DBFS = -1.6                   # teto do limitador (pico de amostra)
PASTA = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(PASTA, "trilha.wav")

NOTE_PC = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
TONICA_PC = 2                      # Re
YO = (0, 2, 5, 7, 9)               # escala yo: Re Mi Sol La Si


def midi(nome):
    pc = NOTE_PC[nome[0]]
    resto = nome[1:]
    if resto[0] == '#':
        pc += 1
        resto = resto[1:]
    elif resto[0] == 'b':
        pc -= 1
        resto = resto[1:]
    return 12 * (int(resto) + 1) + pc


def hz(nome):
    return 440.0 * 2.0 ** ((midi(nome) - 69) / 12.0)


def na_escala(nome):
    return (midi(nome) - TONICA_PC) % 12 in YO


def tb(compasso, tempo=0.0):
    """Instante (s) do tempo `tempo` (0..4) do compasso `compasso` (1 = 1,7 s)."""
    return T0 + (compasso - 1) * BAR + tempo * BEAT


# ----------------------------------------------------------------------------
# PARTITURA (dados).  Cada evento: (instante_s, duracao_s, nota, intensidade)
# ----------------------------------------------------------------------------
# Melodia do koto 1 -- por compasso: (tempo, nota, duracao em tempos, intensidade)
# Forma: A (c.1-2, termina aberta em La) | A' (c.3-4, resolve em Re) |
#        B (c.5-6, sequencia descendente) | cadencia (c.7) | Re final (15,0 s)
MELODIA = {
    1: [(0, 'A5', 1.5, .95), (1.5, 'B5', .5, .70), (2, 'A5', .5, .80),
        (2.5, 'G5', .5, .72), (3, 'E5', 1, .82)],
    2: [(0, 'G5', .5, .93), (.5, 'A5', .5, .72), (1, 'G5', .5, .78),
        (1.5, 'E5', .5, .72), (2, 'D5', .5, .80), (2.5, 'B4', .5, .72),
        (3, 'A4', 1, .84)],
    3: [(0, 'A5', 1.5, .95), (1.5, 'B5', .5, .72), (2, 'A5', .5, .80),
        (2.5, 'G5', .5, .72), (3, 'E5', .5, .76), (3.5, 'G5', .5, .78)],
    4: [(0, 'A5', .5, .93), (.5, 'G5', .5, .74), (1, 'E5', .5, .78),
        (1.5, 'G5', .5, .74), (2, 'D5', 2, .90)],
    5: [(0, 'B5', 1, .97), (1, 'B5', .5, .76), (1.5, 'A5', .5, .72),
        (2, 'G5', 1, .86), (3, 'E5', .5, .74), (3.5, 'G5', .5, .78)],
    6: [(0, 'A5', 1, .95), (1, 'A5', .5, .76), (1.5, 'G5', .5, .72),
        (2, 'E5', 1, .86), (3, 'D5', .5, .74), (3.5, 'E5', .5, .78)],
    7: [(0, 'G5', .5, .93), (.5, 'B5', .5, .82), (1, 'A5', 1, .92),
        (2, 'B5', .5, .84), (2.5, 'A5', .5, .78), (3, 'E5', 1, .86)],
}
# Dobra de oitava abaixo nos tempos fortes (tecnica "awase-zume" do koto)
OITAVA_BAIXA = {1: 'A4', 2: 'G4', 3: 'A4', 4: 'A4', 5: 'B4', 6: 'A4', 7: 'G4'}

# Baixo (koto grave): tempos 1 e 3 de cada compasso
BAIXO = {1: ('D3', 'A3'), 2: ('D3', 'A3'), 3: ('D3', 'A3'), 4: ('G3', 'D3'),
         5: ('G3', 'D3'), 6: ('A3', 'E3'), 7: ('G3', 'A3')}

# Koto 2 / shamisen: acordes de duas notas nos contratempos (tempos 2 e 4)
ACORDES = {
    1: [(1, ('D4', 'A4'), .70), (3, ('D4', 'A4'), .66), (3.5, ('A4',), .56)],
    2: [(1, ('D4', 'A4'), .70), (3, ('E4', 'A4'), .66), (3.5, ('E4',), .56)],
    3: [(1, ('D4', 'A4'), .72), (1.5, ('A4',), .52), (3, ('D4', 'A4'), .68),
        (3.5, ('A4',), .56)],
    4: [(1, ('G4', 'B4'), .72), (1.5, ('D4',), .52), (3, ('A4',), .62),
        (3.5, ('B4',), .68)],
    5: [(1, ('G4', 'B4'), .74), (1.5, ('D4',), .54), (3, ('G4', 'B4'), .70),
        (3.5, ('D4',), .56)],
    6: [(1, ('E4', 'A4'), .74), (1.5, ('E4',), .54), (3, ('E4', 'B4'), .70),
        (3.5, ('E4',), .56)],
    7: [(1, ('G4', 'B4'), .76), (1.5, ('D4',), .54), (3, ('E4', 'A4'), .74),
        (3.5, ('E4',), .58)],
}

# Shakuhachi: contracanto lento (quintas sobre o baixo)
FLAUTA = [  # (compasso, tempo, nota, duracao em tempos, intensidade)
    (3, 0, 'D5', 4, .62),
    (4, 0, 'B4', 2, .58), (4, 2, 'A4', 2, .58),
    (5, 0, 'B4', 2, .64), (5, 2, 'D5', 2, .66),
    (6, 0, 'E5', 2, .66), (6, 2, 'B4', 2, .62),
    (7, 0, 'D5', 2, .66), (7, 2, 'E5', 2, .70),
]


def montar_partitura():
    P = {k: [] for k in ('koto1', 'baixo', 'koto2', 'taiko', 'bloco', 'flauta')}

    # ---------------- introducao (0 - 1,7 s) ----------------
    # acorde de abertura arpejado (Re-La-Re-La) e glissando ascendente na escala
    for i, (n, v) in enumerate([('D3', .85), ('A3', .72), ('D4', .72), ('A4', .78)]):
        P['baixo' if i < 2 else 'koto1'].append((0.0 + 0.03 * i, 1.5, n, v))
    gliss = ['D4', 'E4', 'G4', 'A4', 'B4', 'D5', 'E5', 'G5']
    for i, n in enumerate(gliss):          # semicolcheias chegando em 1,7 s
        P['koto1'].append((T0 - (8 - i) * BEAT / 4, BEAT / 4, n, 0.46 + 0.05 * i))
    P['flauta'].append((0.22, 1.36, 'A4', .50))
    P['taiko'].append((0.0, 0.6, 'A2', .55))
    P['taiko'].append((T0 - BEAT, 0.4, 'A2', .40))
    P['taiko'].append((T0 - BEAT / 2, 0.4, 'A2', .55))

    # ---------------- compassos 1 a 7 ----------------
    for c in range(1, 8):
        for (t, n, d, v) in MELODIA[c]:
            P['koto1'].append((tb(c, t), d * BEAT, n, v))
        P['koto1'].append((tb(c, 0), BEAT, OITAVA_BAIXA[c], .55))
        b1, b2 = BAIXO[c]
        P['baixo'].append((tb(c, 0), 2 * BEAT, b1, .92))
        P['baixo'].append((tb(c, 2), 2 * BEAT, b2, .70))
        for (t, notas, v) in ACORDES[c]:
            for j, n in enumerate(notas):
                P['koto2'].append((tb(c, t) + 0.012 * j, BEAT / 2, n, v * (1 - 0.06 * j)))
        # taiko: "DON" no tempo forte (troca de cena), "don" leve no tempo 3
        P['taiko'].append((tb(c, 0), 0.7, 'D2', 1.0))
        P['taiko'].append((tb(c, 2), 0.5, 'A2', .50))
        # bloco de madeira nos contratempos (tempos 2 e 4)
        P['bloco'].append((tb(c, 1), 0.12, 'A5', .62))
        P['bloco'].append((tb(c, 3), 0.12, 'A5', .58))
        if c in (2, 4, 6):
            P['bloco'].append((tb(c, 3.5), 0.12, 'D6', .40))
        if c >= 5:                                   # secao B: um pouco mais cheia
            P['bloco'].append((tb(c, 0.5), 0.12, 'D6', .28))
            P['bloco'].append((tb(c, 2.5), 0.12, 'D6', .28))
    # ornamentos (apojaturas curtas do koto)
    P['koto1'].append((tb(3, 0) - 0.07, 0.07, 'G5', .50))
    P['koto1'].append((tb(5, 0) - 0.07, 0.07, 'A5', .52))
    # viradas do taiko
    P['taiko'].append((tb(4, 3), 0.4, 'A2', .42))
    P['taiko'].append((tb(4, 3.5), 0.4, 'A2', .58))
    P['taiko'].append((tb(7, 2.5), 0.4, 'A2', .38))
    P['taiko'].append((tb(7, 3), 0.4, 'A2', .50))
    P['taiko'].append((tb(7, 3.5), 0.4, 'A2', .64))
    for (c, t, n, d, v) in FLAUTA:
        P['flauta'].append((tb(c, t), d * BEAT - 0.06, n, v))

    # ---------------- final (15,0 s): acorde de Re que ressoa ----------------
    tf = T_FINAL
    P['baixo'].append((tf, 1.9, 'D3', .95))
    P['koto1'].append((tf, 1.9, 'D5', .95))
    P['baixo'].append((tf + 0.025, 1.9, 'A3', .76))
    P['koto2'].append((tf + 0.050, 1.9, 'D4', .80))
    P['koto2'].append((tf + 0.075, 1.9, 'A4', .76))
    P['koto1'].append((tf + BEAT / 2, 1.6, 'A5', .50))     # "ta-da-ding" final
    P['koto1'].append((tf + BEAT, 1.4, 'D6', .55))
    P['taiko'].append((tf, 0.8, 'D2', 1.0))
    P['bloco'].append((tf, 0.12, 'A5', .50))
    P['flauta'].append((tf, 1.70, 'D5', .74))
    for k in P:
        P[k].sort(key=lambda e: e[0])
    return P


# ----------------------------------------------------------------------------
# Utilidades de DSP
# ----------------------------------------------------------------------------
def fade_in(x, ms):
    n = min(len(x), max(2, int(SR * ms / 1000.0)))
    x[:n] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(n) / n)


def soltar(x, inicio_s, rel_s):
    """Decaimento suave (cosseno) ate zero a partir de inicio_s."""
    i0 = min(len(x), int(inicio_s * SR))
    n = len(x) - i0
    if n > 0:
        m = min(n, max(2, int(rel_s * SR)))
        x[i0:i0 + m] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(m) / m)
        x[i0 + m:] = 0.0


def ruido_filtrado(n, rng, f_lo, f_hi, ordem=2):
    x = rng.standard_normal(n)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    H = 1.0 / np.sqrt(1.0 + (f_lo / np.maximum(f, 1e-9)) ** (2 * ordem))
    H = H / np.sqrt(1.0 + (f / f_hi) ** (2 * ordem))
    y = np.fft.irfft(X * H, n)
    return y / (np.sqrt(np.mean(y * y)) + 1e-12)


def filtro_fft(x, hp=None, lp=None, ordem_hp=3, ordem_lp=2):
    """Filtro de fase zero (resposta de magnitude Butterworth) no dominio da frequencia."""
    n = x.shape[0]
    nfft = 1 << int(math.ceil(math.log2(n + SR)))
    X = np.fft.rfft(x, nfft, axis=0)
    f = np.fft.rfftfreq(nfft, 1.0 / SR)
    H = np.ones_like(f)
    if hp:
        H = H / np.sqrt(1.0 + (hp / np.maximum(f, 1e-9)) ** (2 * ordem_hp))
    if lp:
        H = H / np.sqrt(1.0 + (f / lp) ** (2 * ordem_lp))
    if x.ndim == 2:
        H = H[:, None]
    return np.fft.irfft(X * H, nfft, axis=0)[:n]


# ----------------------------------------------------------------------------
# Instrumentos
# ----------------------------------------------------------------------------
def corda(freq, dur, vel, rng, tau_escala=1.0, brilho=0.0, ponto=0.14,
          rel=0.12, clique=0.10, corpo=0.08, vibrato=False, amort=1.05):
    """
    Corda pincada (koto / shamisen) por sintese modal -- equivalente a um
    Karplus-Strong com dedilhado ideal: cada harmonico k tem amplitude
    sin(k*pi*ponto)/k^alfa e decai com 1/tau = 1/tau1 + c*f^2 (os agudos somem
    em poucas dezenas de ms, entao nao sobra zumbido metalico).
    """
    n = int((dur + rel) * SR)
    t = np.arange(n) / SR
    # afinacao levemente alta no ataque (tensao da corda), assentando em 60 ms
    tt = t + 0.0022 * vel * 0.06 * (1.0 - np.exp(-t / 0.06))
    if vibrato:      # "yuri": vibrato leve nas notas longas
        prof = 0.0030 * np.clip((t - 0.30) / 0.45, 0.0, 1.0)
        tt = tt + np.cumsum(prof * np.sin(2 * np.pi * 5.2 * t)) / SR
    alfa = 1.05 + 0.38 * max(0.0, math.log2(freq / 440.0)) + 0.55 * (1.0 - vel) - brilho
    tau1 = 0.30 * (440.0 / freq) ** 0.30 * tau_escala
    inarm = 4e-5
    out = np.zeros(n)
    norma = 0.0
    for k in range(1, 64):
        fk = k * freq * math.sqrt(1.0 + inarm * k * k)
        if fk > 8500.0:
            break
        a = math.sin(math.pi * k * ponto) / k ** alfa
        a *= 1.0 + 0.10 * rng.standard_normal()
        tau = 1.0 / (1.0 / tau1 + amort * (fk / 1000.0) ** 2)
        env = 0.72 * np.exp(-t / tau) + 0.28 * np.exp(-t / (3.2 * tau))
        if k <= 6:   # batimento lento (duas polarizacoes da corda): som mais vivo
            env = env * (1.0 + 0.10 * np.sin(2 * np.pi * rng.uniform(0.5, 2.2) * t
                                             + rng.uniform(0, 2 * np.pi)))
        out += a * env * np.sin(2 * np.pi * fk * tt + rng.uniform(0, 2 * np.pi))
        norma += a * a
    out /= math.sqrt(norma)
    nb = min(n, int(0.03 * SR))
    tbv = np.arange(nb) / SR
    if clique > 0:   # estalo da unha (tsume), curto e filtrado
        out[:nb] += clique * ruido_filtrado(nb, rng, 1500.0, 4500.0) * np.exp(-tbv / 0.0035)
    if corpo > 0:    # "toc" do corpo de madeira
        out[:nb] += corpo * (np.sin(2 * np.pi * 220.0 * tbv) +
                             0.6 * np.sin(2 * np.pi * 293.66 * tbv + 1.0)) * np.exp(-tbv / 0.011)
    fade_in(out, 1.5)
    soltar(out, dur, rel)
    return out * vel ** 1.4


def taiko(freq, dur, vel, rng):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = freq * (1.0 + (0.25 + 0.30 * vel) * np.exp(-t / 0.020))   # afinacao cai no ataque
    ph = 2 * np.pi * np.cumsum(f) / SR
    d = 0.11 + 0.07 * vel
    x = (np.sin(ph) * np.exp(-t / d)
         + 0.62 * np.sin(1.59 * ph + 0.4) * np.exp(-t / (0.65 * d))
         + 0.42 * np.sin(2.14 * ph + 1.0) * np.exp(-t / (0.50 * d))
         + 0.32 * np.sin(2.65 * ph + 2.0) * np.exp(-t / (0.38 * d))
         + 0.24 * np.sin(3.16 * ph + 0.7) * np.exp(-t / (0.30 * d))
         + 0.16 * np.sin(3.65 * ph + 1.6) * np.exp(-t / (0.24 * d)))
    x += (0.28 + 0.32 * vel) * ruido_filtrado(n, rng, 180.0, 1700.0) * np.exp(-t / 0.014)
    x = np.tanh(1.1 * x) / 1.1
    fade_in(x, 2.5)
    soltar(x, dur - 0.12, 0.12)
    return x * vel ** 1.3


def bloco(freq, dur, vel, rng):
    n = int(0.17 * SR)
    t = np.arange(n) / SR
    x = (np.sin(2 * np.pi * freq * t) * np.exp(-t / 0.023)
         + 0.42 * np.sin(2 * np.pi * 2.47 * freq * t + 0.5) * np.exp(-t / 0.009)
         + 0.16 * np.sin(2 * np.pi * 4.20 * freq * t + 1.0) * np.exp(-t / 0.004))
    x += 0.22 * ruido_filtrado(n, rng, 1500.0, 5500.0) * np.exp(-t / 0.002)
    fade_in(x, 0.8)
    soltar(x, 0.11, 0.05)
    return x * vel


def shakuhachi(freq, dur, vel, rng):
    rel = 0.20
    n = int((dur + rel) * SR)
    t = np.arange(n) / SR
    sobe = np.clip((t - 0.32) / 0.5, 0.0, 1.0)
    fase_v = rng.uniform(0, 2 * np.pi)
    cents = -28.0 * np.exp(-t / 0.045) + 13.0 * sobe * np.sin(2 * np.pi * 5.0 * t + fase_v)
    f = freq * 2.0 ** (cents / 1200.0)
    ph = 2 * np.pi * np.cumsum(f) / SR
    tom = (np.sin(ph) + 0.30 * np.sin(2 * ph + 0.3) + 0.11 * np.sin(3 * ph + 1.2)
           + 0.04 * np.sin(4 * ph + 0.5))
    sopro = ruido_filtrado(n, rng, freq * 0.9, freq * 3.2, ordem=1)
    chiado = ruido_filtrado(n, rng, 2500.0, 6500.0, ordem=1)
    ataque = np.clip(t / 0.10, 0.0, 1.0)
    ataque = 0.5 - 0.5 * np.cos(np.pi * ataque)
    cresc = 0.85 + 0.15 * np.clip(t / max(dur, 1e-3), 0.0, 1.0)
    trem = 1.0 + 0.07 * sobe * np.sin(2 * np.pi * 5.0 * t + fase_v + 1.3)
    x = ataque * cresc * trem * (0.80 * tom + sopro * (0.10 + 0.22 * np.exp(-t / 0.07))
                                 + 0.022 * chiado)
    soltar(x, dur, rel)
    return x * vel


# instrumento -> pan [-1..1], ganho do canal, envio de reverberacao
CANAIS = {
    'koto1':  dict(pan=-0.18, ganho=1.00, rev=0.30),
    'baixo':  dict(pan=0.00,  ganho=0.90, rev=0.14),
    'koto2':  dict(pan=0.30,  ganho=0.62, rev=0.24),
    'taiko':  dict(pan=0.00,  ganho=1.05, rev=0.10),
    'bloco':  dict(pan=0.34,  ganho=0.68, rev=0.30),
    'flauta': dict(pan=-0.28, ganho=0.34, rev=0.45),
}
GANHO_REVERB = 0.30
# Cordas soam ate a mesma corda ser pincada de novo (como no koto de verdade),
# limitadas a este tempo maximo de ressonancia (s):
RESSOA_MAX = {'koto1': 1.8, 'baixo': 1.5, 'koto2': 0.8}


def sintetizar_nota(inst, freq, dur, vel, rng, soa=None, cortada=False, final=False):
    if inst in RESSOA_MAX:
        soa = soa if soa else dur
        k = 2.2 if final else 1.0          # o acorde final ressoa mais
        rel = 0.045 if cortada else 0.16
        if inst == 'koto1':
            return corda(freq, soa, vel, rng, tau_escala=k, vibrato=(dur >= 0.9),
                         amort=0.75, rel=rel)
        if inst == 'baixo':
            return corda(freq, soa, vel, rng, tau_escala=1.15 * k, brilho=-0.10, ponto=0.17,
                         clique=0.06, corpo=0.10, amort=0.90, rel=rel)
        # koto 2 com timbre de shamisen: mais curto e seco
        return corda(freq, soa, vel, rng, tau_escala=0.60 * (k * 1.5 if final else 1.0),
                     brilho=-0.12, ponto=0.21, clique=0.12, corpo=0.12, rel=rel)
    if inst == 'taiko':
        return taiko(freq, dur, vel, rng)
    if inst == 'bloco':
        return bloco(freq, dur, vel, rng)
    if inst == 'flauta':
        return shakuhachi(freq, dur, vel, rng)
    raise ValueError(inst)


def reverberacao(envio, rng, rt60=1.15, pre=0.014):
    """Sala pequena: resposta ao impulso sintetica (ruido com decaimento), L/R
    parcialmente correlacionados para manter a compatibilidade com mono."""
    n = int(SR * rt60 * 1.25)
    t = np.arange(n) / SR
    env = np.exp(-6.91 * t / rt60) * np.clip(t / 0.004, 0.0, 1.0)
    comum = rng.standard_normal(n)
    irs = []
    for _ in range(2):
        ir = (0.62 * comum + 0.78 * rng.standard_normal(n)) * env
        ir = filtro_fft(ir, hp=280.0, lp=4200.0, ordem_hp=1, ordem_lp=1)
        ir /= math.sqrt(np.sum(ir * ir))
        irs.append(np.concatenate([np.zeros(int(pre * SR)), ir]))
    m = len(envio) + len(irs[0])
    nfft = 1 << int(math.ceil(math.log2(m)))
    E = np.fft.rfft(envio, nfft)
    out = np.zeros((len(envio), 2))
    for ch in range(2):
        out[:, ch] = np.fft.irfft(E * np.fft.rfft(irs[ch], nfft), nfft)[:len(envio)]
    return out


# ----------------------------------------------------------------------------
# Medicao (ITU-R BS.1770 aproximada) e limitador
# ----------------------------------------------------------------------------
def ponderacao_k(x):
    n = x.shape[0]
    X = np.fft.rfft(x, axis=0)
    z = np.exp(-1j * 2 * np.pi * np.fft.rfftfreq(n))
    b1 = (1.53512485958697, -2.69169618940638, 1.19839281085285)
    a1 = (1.0, -1.69065929318241, 0.73248077421585)
    b2 = (1.0, -2.0, 1.0)
    a2 = (1.0, -1.99004745483398, 0.99007225036621)
    H = ((b1[0] + b1[1] * z + b1[2] * z * z) / (a1[0] + a1[1] * z + a1[2] * z * z) *
         (b2[0] + b2[1] * z + b2[2] * z * z) / (a2[0] + a2[1] * z + a2[2] * z * z))
    return np.fft.irfft(X * H[:, None], n, axis=0)


def lufs_integrado(x):
    y = ponderacao_k(x)
    bl, hop = int(0.4 * SR), int(0.1 * SR)
    cs = np.concatenate([np.zeros((1, 2)), np.cumsum(y * y, axis=0)])
    ini = np.arange(0, len(y) - bl + 1, hop)
    z = (cs[ini + bl] - cs[ini]) / bl          # potencia media por bloco e canal
    p = z.sum(axis=1)
    l = -0.691 + 10 * np.log10(np.maximum(p, 1e-12))
    p1 = p[l > -70.0]
    if len(p1) == 0:
        return -99.0
    rel = -0.691 + 10 * np.log10(p1.mean()) - 10.0
    p2 = p[(l > -70.0) & (l > rel)]
    return float(-0.691 + 10 * np.log10(p2.mean()))


def _min_adiante(a, w):
    res = a.copy()
    alcance = 1
    while alcance < w + 1:
        s = min(alcance, w + 1 - alcance)
        res[:-s] = np.minimum(res[:-s], res[s:])
        alcance += s
    return res


def limitador(x, teto, janela_ms=6.0):
    """Limitador de pico com antecipacao (fase zero): a curva de ganho e o minimo
    deslizante do ganho necessario, suavizado por uma janela de Hann -- nao gera
    estalo e nunca passa do teto."""
    pico = np.max(np.abs(x), axis=1)
    g = np.minimum(1.0, teto / np.maximum(pico, 1e-12))
    w = int(SR * janela_ms / 1000.0)
    gmin = np.minimum(_min_adiante(g, w), _min_adiante(g[::-1], w)[::-1])
    h = np.hanning(2 * w + 3)[1:-1]
    h /= h.sum()
    gp = np.concatenate([np.ones(w), gmin, np.ones(w)])
    gs = np.convolve(gp, h, mode='valid')
    return x * gs[:, None], gs


# ----------------------------------------------------------------------------
# Render
# ----------------------------------------------------------------------------
def renderizar(P):
    rng = np.random.default_rng(20261129)
    folga = int(2.5 * SR)
    barras = {}
    envio = np.zeros(NS + folga)
    for inst, eventos in P.items():
        cfg = CANAIS[inst]
        th = (cfg['pan'] + 1.0) * math.pi / 4.0
        gl, gr = math.cos(th) * math.sqrt(2), math.sin(th) * math.sqrt(2)
        mono = np.zeros(NS + folga)
        for i, (t, d, nota, v) in enumerate(eventos):
            soa, cortada, final = None, False, t >= T_FINAL - 1e-6
            if inst in RESSOA_MAX:
                soa = 2.0 if final else max(d, RESSOA_MAX[inst])
                prox = [e[0] for e in eventos[i + 1:] if e[2] == nota and e[0] > t + 0.02]
                if prox and prox[0] - t - 0.012 < soa:
                    soa, cortada = prox[0] - t - 0.012, True
            # "humanizacao" leve: fora dos tempos fortes, +-3 ms e +-4% de intensidade
            no_forte = abs((t - T0) / BAR - round((t - T0) / BAR)) < 1e-6
            if not no_forte and not final and t > 0.2:
                t = t + rng.uniform(-0.003, 0.003)
                v = float(np.clip(v * (1.0 + 0.04 * rng.standard_normal()), 0.2, 1.0))
            y = sintetizar_nota(inst, hz(nota), d, v, rng, soa, cortada, final)
            i0 = int(round(t * SR))
            mono[i0:i0 + len(y)] += y[:len(mono) - i0]
        mono *= cfg['ganho']
        barras[inst] = np.stack([mono * gl, mono * gr], axis=1)[:NS] * 0.7071
        envio += mono * cfg['rev']
    barras['reverb'] = reverberacao(envio, rng)[:NS] * GANHO_REVERB
    return barras


def masterizar(barras):
    mix = np.zeros((NS, 2))
    for b in barras.values():
        mix += b
    # passa-altas 48 Hz (nada forte abaixo de 50 Hz) e passa-baixas suave em 11 kHz
    mix = filtro_fft(mix, hp=48.0, lp=11000.0, ordem_hp=3, ordem_lp=2)
    # fade de entrada minimo e fade de saida no ultimo 1,2 s
    env = np.ones(NS)
    ni = int(0.003 * SR)
    env[:ni] = 0.5 - 0.5 * np.cos(np.pi * np.arange(ni) / ni)
    nf = int(1.2 * SR)
    env[NS - nf:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(1, nf + 1) / nf)
    mix *= env[:, None]
    teto = 10 ** (TETO_DBFS / 20.0)
    g = 0.25
    for _ in range(8):
        out, gs = limitador(mix * g, teto)
        l = lufs_integrado(out)
        if abs(l - ALVO_LUFS) < 0.02:
            break
        g *= 10 ** ((ALVO_LUFS - l) / 20.0)
    out[0] = 0.0
    out[-1] = 0.0
    return out, gs, g


def gravar_wav(caminho, x):
    pcm = np.round(np.clip(x, -1.0, 1.0) * 32767.0).astype('<i2')
    with wave.open(caminho, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return pcm


# ----------------------------------------------------------------------------
# Conferencias
# ----------------------------------------------------------------------------
def conferir_partitura(P):
    fora = []
    total = 0
    faixa = [1e9, 0.0]
    for inst, eventos in P.items():
        for (t, d, nota, v) in eventos:
            total += 1
            if not na_escala(nota):
                fora.append((inst, round(t, 3), nota))
            if inst not in ('taiko',):
                faixa[0] = min(faixa[0], hz(nota))
                faixa[1] = max(faixa[1], hz(nota))
    ataques = {}
    for T in [T0] + CENAS + [T_FINAL]:
        quem = sorted({inst for inst, ev in P.items() for e in ev if abs(e[0] - T) < 0.002})
        ataques['%.1f' % T] = quem
    return dict(total_notas=total, notas_fora_da_escala=len(fora), fora=fora,
                fundamental_min_hz=round(faixa[0], 1), fundamental_max_hz=round(faixa[1], 1),
                ataques_na_partitura=ataques)


def conferir_audio(x, gs):
    mono = x.mean(axis=1)
    r = {}
    r['amostras'] = int(x.shape[0])
    r['duracao_s'] = x.shape[0] / SR
    r['pico_amostra_dbfs'] = round(20 * math.log10(np.max(np.abs(x))), 2)
    r['lufs_estimado'] = round(lufs_integrado(x), 2)
    r['lufs_mono_estimado'] = round(lufs_integrado(np.stack([mono, mono], axis=1)), 2)
    r['correlacao_LR'] = round(float(np.corrcoef(x[:, 0], x[:, 1])[0, 1]), 3)
    r['reducao_max_limitador_db'] = round(-20 * math.log10(gs.min()), 2)
    r['fracao_tempo_limitando'] = round(float(np.mean(gs < 0.99)), 4)
    # energia por faixa de frequencia
    X = np.abs(np.fft.rfft(mono)) ** 2
    f = np.fft.rfftfreq(len(mono), 1.0 / SR)
    tot = X.sum()
    for nome, lo, hi in (('abaixo_50Hz', 0, 50), ('50_200Hz', 50, 200), ('200_2kHz', 200, 2000),
                         ('2k_6kHz', 2000, 6000), ('acima_6kHz', 6000, 24001)):
        r['energia_db_' + nome] = round(10 * math.log10(X[(f >= lo) & (f < hi)].sum() / tot + 1e-15), 1)
    r['centroide_hz'] = round(float((f * X).sum() / tot), 0)
    # ataque em cada troca de cena: nivel nos 40 ms depois x 40 ms antes
    w = int(0.040 * SR)
    at = {}
    for T in [T0] + CENAS + [T_FINAL]:
        i = int(round(T * SR))
        antes = math.sqrt(np.mean(mono[i - w:i] ** 2)) + 1e-9
        depois = math.sqrt(np.mean(mono[i:i + w] ** 2)) + 1e-9
        at['%.1f' % T] = round(20 * math.log10(depois / antes), 1)
    r['salto_de_nivel_db_nas_trocas'] = at
    # instante exato do ataque perto de cada troca (envelope de 4 ms, passo de 1 ms):
    # primeiro ponto em que o nivel sobe 6 dB acima do nivel logo antes da troca
    desvio = {}
    j = int(0.004 * SR)
    for T in [T0] + CENAS + [T_FINAL]:
        i = int(round(T * SR))
        base = math.sqrt(np.mean(mono[i - int(0.03 * SR):i - int(0.008 * SR)] ** 2)) + 1e-9
        achou = None
        for ms in range(-8, 40):
            k = i + int(ms * SR / 1000)
            if math.sqrt(np.mean(mono[k:k + j] ** 2)) > 2.0 * base:
                achou = ms
                break
        desvio['%.1f' % T] = achou
    r['ataque_desvio_ms_nas_trocas'] = desvio
    # silencio no meio: menor RMS em janelas de 100 ms entre 0,05 s e 15,7 s
    h = int(0.1 * SR)
    niveis = [20 * math.log10(math.sqrt(np.mean(mono[i:i + h] ** 2)) + 1e-9)
              for i in range(int(0.05 * SR), int(15.7 * SR) - h, h // 2)]
    r['rms_100ms_min_db'] = round(min(niveis), 1)
    r['rms_100ms_max_db'] = round(max(niveis), 1)
    # estalos: maior salto entre amostras vizinhas (fundo de escala = 2,0)
    r['maior_salto_entre_amostras'] = round(float(np.max(np.abs(np.diff(x, axis=0)))), 4)
    r['inicio_e_fim_em_zero'] = bool(np.all(x[0] == 0) and np.all(x[-1] == 0))
    return r


def medir_ffmpeg(caminho):
    r = {}
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                        'stream=sample_rate,channels,bits_per_sample,duration,duration_ts',
                        '-of', 'json', caminho], capture_output=True, text=True)
    r['ffprobe'] = json.loads(p.stdout)['streams'][0]
    p = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', caminho, '-af',
                        'ebur128=peak=true', '-f', 'null', '-'], capture_output=True, text=True)
    resumo = p.stderr[p.stderr.rfind('Summary:'):]
    for linha in resumo.splitlines():
        linha = linha.strip()
        if linha.startswith('I:'):
            r['lufs_integrado'] = float(linha.split()[1])
        elif linha.startswith('LRA:'):
            r['lra'] = float(linha.split()[1])
        elif linha.startswith('Peak:'):
            r['pico_real_dbfs'] = float(linha.split()[1])
    return r


def main():
    P = montar_partitura()
    rel = {'partitura': conferir_partitura(P)}
    barras = renderizar(P)
    rel['nivel_por_canal_lufs'] = {k: round(lufs_integrado(v), 1) for k, v in barras.items()}
    out, gs, g = masterizar(barras)
    gravar_wav(OUT, out)
    rel['audio'] = conferir_audio(out, gs)
    rel['ganho_master'] = round(g, 4)
    rel['wav'] = OUT
    if '--medir' in sys.argv:
        rel['ffmpeg'] = medir_ffmpeg(OUT)
    if '--partitura' in sys.argv:
        rel['eventos'] = {k: [(round(t, 4), round(d, 3), n, v) for (t, d, n, v) in ev]
                          for k, ev in P.items()}
    print(json.dumps(rel, indent=1, ensure_ascii=False))


if __name__ == '__main__':
    main()
