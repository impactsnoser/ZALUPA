import { useEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { Ton } from "../ui/Icons";

const RW = 230;
const RH = 96;
const ROCKET_CURVE: [number, number, number, number, number, number, number, number] = [
  14, 82, 74, 78, 132, 52, 204, 16,
];
const MINI_STARS: [number, number, number][] = [
  [26, 18, 1.4], [58, 34, 1], [92, 12, 1.6], [124, 40, 1], [156, 20, 1.3],
  [186, 44, 1], [44, 62, 1.2], [104, 70, 1], [168, 66, 1.4], [214, 30, 1.1],
];

function rocketPoint(t: number): [number, number] {
  const [x0, y0, x1, y1, x2, y2, x3, y3] = ROCKET_CURVE;
  const mt = 1 - t;
  const a = mt * mt * mt;
  const b = 3 * mt * mt * t;
  const c = 3 * mt * t * t;
  const d = t * t * t;
  return [a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3];
}

function drawMiniRocket(ctx: CanvasRenderingContext2D, t: number, time: number) {
  const [x0, y0, x1, y1, x2, y2, x3, y3] = ROCKET_CURVE;
  ctx.clearRect(0, 0, RW, RH);
  ctx.fillStyle = "rgba(255,255,255,0.65)";
  for (const [sx, sy, sr] of MINI_STARS) {
    ctx.beginPath();
    ctx.arc(sx, sy, sr, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.strokeStyle = "rgba(255,255,255,0.10)";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(x0, y0);
  ctx.bezierCurveTo(x1, y1, x2, y2, x3, y3);
  ctx.stroke();
  if (t > 0.01) {
    const grad = ctx.createLinearGradient(x0, y0, x3, y3);
    grad.addColorStop(0, "#a01a52");
    grad.addColorStop(0.55, "#ff2f7e");
    grad.addColorStop(1, "#ff9dbc");
    ctx.strokeStyle = grad;
    ctx.lineWidth = 3.2;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    const steps = Math.max(2, Math.round(30 * t));
    for (let i = 1; i <= steps; i += 1) {
      const [px, py] = rocketPoint((t * i) / steps);
      ctx.lineTo(px, py);
    }
    ctx.stroke();
  }
  const [rx, ry] = rocketPoint(t);
  const flick = 0.86 + Math.sin(time * 22) * 0.14;
  ctx.save();
  ctx.translate(rx, ry);
  ctx.rotate(-0.42 - 0.12 * t);
  const flame = ctx.createLinearGradient(-34, 0, -10, 0);
  flame.addColorStop(0, "rgba(255,82,33,0)");
  flame.addColorStop(0.5, "#ffb52e");
  flame.addColorStop(1, "#fff3a8");
  ctx.fillStyle = flame;
  ctx.beginPath();
  ctx.moveTo(-10, -4);
  ctx.quadraticCurveTo(-24, -6 * flick, -36, 0);
  ctx.quadraticCurveTo(-24, 6 * flick, -10, 4);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = "#b9c2cc";
  ctx.beginPath();
  ctx.moveTo(-12, -2);
  ctx.lineTo(-20, -10);
  ctx.lineTo(-8, -8);
  ctx.closePath();
  ctx.moveTo(-12, 2);
  ctx.lineTo(-20, 10);
  ctx.lineTo(-8, 8);
  ctx.closePath();
  ctx.fill();
  const body = ctx.createLinearGradient(0, -8, 0, 8);
  body.addColorStop(0, "#ffffff");
  body.addColorStop(1, "#a8a8a8");
  ctx.fillStyle = body;
  ctx.strokeStyle = "#888888";
  ctx.lineWidth = 1.1;
  ctx.beginPath();
  ctx.ellipse(0, 0, 14, 6.5, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#2584f5";
  ctx.beginPath();
  ctx.arc(5, -1, 3.2, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function RocketMiniPreview() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(2, 0, 0, 2, 0, 0);
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      drawMiniRocket(ctx, 0.55, 0);
      return;
    }
    let raf = 0;
    const DURATION_MS = 4200;
    const HOLD_MS = 350;
    const frame = (now: number) => {
      const cycle = (now % (DURATION_MS + HOLD_MS)) / DURATION_MS;
      const t = Math.min(1, cycle);
      drawMiniRocket(ctx, t, now / 1000);
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, []);
  return <canvas ref={ref} className="rocket-mini-canvas" width={RW * 2} height={RH * 2} aria-hidden="true" />;
}

function UpgradePreview() {
  return (
    <>
      <img src="/prizes/vicecream.png" alt="" loading="lazy" draggable={false}
        style={{ position: "absolute", left: 6, bottom: 8, width: 44, height: 44, transform: "rotate(-10deg)" }} />
      <div className="upg-mini-ring">
        <span className="upg-mini-needle" aria-hidden="true" />
        <b>50%</b>
      </div>
      <img src="/prizes/swisswatch.png" alt="" loading="lazy" draggable={false}
        style={{ position: "absolute", right: 6, bottom: 8, width: 44, height: 44, transform: "rotate(9deg)" }} />
    </>
  );
}

function CraftPreview() {
  return (
    <div className="craft-mini">
      <div className="craft-mini-row">
        <img src="/prizes/vicecream.png" alt="" loading="lazy" draggable={false} />
        <img src="/prizes/poolfloat.png" alt="" loading="lazy" draggable={false} />
        <img src="/prizes/lunarsnake.png" alt="" loading="lazy" draggable={false} />
      </div>
      <span className="craft-mini-arrow">↓</span>
      <img className="craft-mini-big" src="/prizes/swisswatch.png" alt="" loading="lazy" draggable={false} />
    </div>
  );
}

const MINE_GRID: ("safe" | "bomb" | "closed")[] = [
  "closed", "safe", "closed", "closed", "safe",
  "safe", "closed", "bomb", "closed", "closed",
  "closed", "safe", "closed", "safe", "closed",
  "safe", "closed", "closed", "bomb", "safe",
  "closed", "closed", "safe", "closed", "closed",
];

function MinesMiniPreview() {
  return (
    <div className="mines-mini" aria-hidden="true">
      {MINE_GRID.map((cell, index) => (
        <span key={index} className={`mines-mini-cell${cell === "safe" ? " safe" : ""}${cell === "bomb" ? " bomb" : ""}`}>
          {cell === "safe" ? <Ton size={12} /> : cell === "bomb" ? "💣" : ""}
        </span>
      ))}
    </div>
  );
}

function BattleMiniPreview() {
  return (
    <div className="battle-mini">
      <img src="/prizes/kissedfrog.png" alt="" loading="lazy" draggable={false} />
      <span className="battle-mini-badge">⚔️</span>
      <img src="/prizes/swisswatch.png" alt="" loading="lazy" draggable={false} />
    </div>
  );
}

type GameTile = {
  id: string;
  text: string;
  glow: string;
  wide?: boolean;
  preview: ReactNode;
};

const GAMES: GameTile[] = [
  { id: "Апгрейд", text: "Обменяй подарок или баланс на более дорогой", glow: "#F2B84B", preview: <UpgradePreview /> },
  { id: "Крафт", text: "Переплавь 3–10 предметов в подарок: выпадет лучше или хуже", glow: "#9A6BFF", preview: <CraftPreview /> },
  { id: "Ракетка", text: "Забери выигрыш до того, как она улетит", glow: "#E8527A", preview: <RocketMiniPreview /> },
  { id: "Мины", text: "Открывай клетки и обходи мины", glow: "#3FBF8A", preview: <MinesMiniPreview /> },
  { id: "Битва кейсов", text: "Открой кейс одновременно с другим игроком — победитель забирает оба приза", glow: "#FF9A4D", wide: true, preview: <BattleMiniPreview /> },
];

export default function GamesPage({ onPlay }: { onPlay: (game: string) => void }) {
  return (
    <section className="page">
      <div className="page-title-row">
        <h1 className="page-title">Игры</h1>
      </div>
      <div className="game-grid">
        {GAMES.map((g) => (
          <button
            key={g.id}
            type="button"
            className={`game-tile${g.wide ? " wide" : ""}`}
            style={{ "--glow": g.glow } as CSSProperties}
            onClick={() => onPlay(g.id)}
            aria-label={`${g.id}: ${g.text}`}
          >
            <span className="game-tile-name">{g.id}</span>
            <span className="game-preview">{g.preview}</span>
            <span className="game-tile-desc">{g.text}</span>
          </button>
        ))}
      </div>
    </section>
  );
}
