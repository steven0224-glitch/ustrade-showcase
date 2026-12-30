"""후보 종목 일봉 차트 PNG — Opus 비전 입력용. matplotlib Agg(헤드리스), 640×360, 120세션.

캔들 + MA20/50/200 + 거래량. 토큰 ≈ (640×360)/750 ≈ 300/장 → 후보 30종 ≈ 9k 토큰(≈$0.04/호출).
"""
import io

import numpy as np

W, H, DPI, SESSIONS = 640, 360, 100, 120


def render_chart_png(ohlc, symbol: str) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    df = ohlc.dropna().tail(SESSIONS)
    full = ohlc.dropna()
    fig, (ax, av) = plt.subplots(2, 1, figsize=(W / DPI, H / DPI), dpi=DPI, sharex=True,
                                 gridspec_kw={"height_ratios": [3, 1], "hspace": 0.05})
    x = np.arange(len(df))
    up = df["Close"].values >= df["Open"].values
    colors = np.where(up, "#d33", "#36c")   # 미국 관행과 반대(한국식 빨강=상승) — 사용자 가독성
    ax.vlines(x, df["Low"].values, df["High"].values, color=colors, linewidth=0.8)
    ax.bar(x, (df["Close"] - df["Open"]).values, bottom=df["Open"].values, color=colors, width=0.7)
    for n, c in ((20, "#e90"), (50, "#09c"), (200, "#666")):
        ma = full["Close"].rolling(n).mean().reindex(df.index)
        if ma.notna().any():
            ax.plot(x, ma.values, color=c, linewidth=1.0, label=f"MA{n}")
    ax.legend(loc="upper left", fontsize=7, frameon=False)
    ax.set_title(f"{symbol}  {df.index[0].date()} ~ {df.index[-1].date()}  close {df['Close'].iloc[-1]:.2f}", fontsize=9)
    ax.grid(alpha=0.2)
    av.bar(x, df["Volume"].values, color=colors, width=0.7)
    av.set_yticks([])
    ticks = x[::20]
    av.set_xticks(ticks)
    av.set_xticklabels([df.index[i].strftime("%m-%d") for i in ticks], fontsize=7)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()
