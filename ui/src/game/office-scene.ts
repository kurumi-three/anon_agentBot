// 桌宠房间的 Phaser 办公室场景。
// 视觉风格移植自 agent-office (packages/ui/src/game/Game.ts),
// 平面图重排成一栋连贯的办公室:统一楼层 + 外墙,房间靠墙,入口在下方。
// 家具按件拆分、depth = 底边 y,桌宠 depth = 脚下 y → 全场 y 排序遮挡。
// 8px 导航网格 + BFS 寻路:桌宠绕开家具、从门进出房间,不穿模。
// 桌宠走位由 Python bridge 的 snapshot 状态驱动(syncAgents),无世界服务器。
import Phaser from 'phaser';
import type { Helper, Task } from '../types';

export const WORLD_W = 640;
export const WORLD_H = 520;

// 楼内地板范围(外面是墙和暗背景)
const FLOOR = { x: 24, y: 40, w: 592, h: 456 };

// 导航网格
const CELL = 8;
const GRID_W = WORLD_W / CELL;
const GRID_H = WORLD_H / CELL;

const CHAR_KEYS = ['char_0', 'char_1', 'char_2', 'char_3', 'char_4', 'char_5'];

type AgentAction = 'work' | 'talk' | 'idle' | 'move';

type AgentVisual = {
  container: Phaser.GameObjects.Container;
  sprite: Phaser.GameObjects.Sprite;
  label: Phaser.GameObjects.Text;
  emote: Phaser.GameObjects.Text;
  focusRing: Phaser.GameObjects.Graphics;
  charKey: string;
  action: AgentAction;
  target: { x: number; y: number } | null;
  moveTween?: Phaser.Tweens.Tween;
  walkSeq: number; // 递增序号,新目标会作废旧的 waypoint 链
  wanderAt: number;
};

export type OfficeSceneCallbacks = {
  onAgentSelect?: (helperId: string | null) => void;
};

// —— 世界锚点(与 drawOffice 的绘制坐标一致) ——

// 工位区:左下,两列三行。椅子在桌下方中央。
const WORKSTATIONS = [
  { desk: { x: 64, y: 252 }, chair: { x: 86, y: 290 } },
  { desk: { x: 64, y: 332 }, chair: { x: 86, y: 370 } },
  { desk: { x: 64, y: 412 }, chair: { x: 86, y: 450 } },
  { desk: { x: 190, y: 252 }, chair: { x: 212, y: 290 } },
  { desk: { x: 190, y: 332 }, chair: { x: 212, y: 370 } },
  { desk: { x: 190, y: 412 }, chair: { x: 212, y: 450 } },
];

// 会议室长桌四周的站位(桌在 86,96,110x56)
const MEETING_SEATS = [
  { x: 100, y: 84 },
  { x: 136, y: 84 },
  { x: 172, y: 84 },
  { x: 100, y: 164 },
  { x: 136, y: 164 },
  { x: 172, y: 164 },
];

// 空闲漫游点:走廊 + 咖啡区空地 + 协作区懒人沙发旁,全部避开家具。
const LOUNGE_SPOTS = [
  // 中央走廊
  { x: 340, y: 260 },
  { x: 360, y: 330 },
  { x: 330, y: 400 },
  { x: 270, y: 220 },
  // 咖啡区空地
  { x: 500, y: 390 },
  { x: 540, y: 425 },
  { x: 450, y: 462 },
  { x: 520, y: 470 },
  // 协作区懒人沙发旁
  { x: 440, y: 192 },
  { x: 490, y: 198 },
];

// 入口(下墙门口),新桌宠从这里进场
const ENTRANCE = { x: 324, y: 468 };

const EMOTES: Record<AgentAction, string> = {
  work: '💻',
  talk: '💬',
  idle: '😌',
  move: '🚶',
};

export class OfficeScene extends Phaser.Scene {
  private callbacks: OfficeSceneCallbacks;
  private agents: Map<string, AgentVisual> = new Map();
  private deskLabels: Phaser.GameObjects.Text[] = [];
  private deskGlows: Phaser.GameObjects.Rectangle[] = [];
  private followTarget: Phaser.GameObjects.Container | null = null;
  private heldMoveKeys: Set<'left' | 'right' | 'up' | 'down'> = new Set();
  private cursors?: Phaser.Types.Input.Keyboard.CursorKeys;
  private ready = false;
  private userZoomed = false;
  private dragPanning = false;
  private dragMoved = 0;
  private nav = new Uint8Array(GRID_W * GRID_H); // 1=障碍
  private pendingSync: { helpers: Helper[]; tasks: Task[] } | null = null;
  private keyDownHandler?: (event: KeyboardEvent) => void;
  private keyUpHandler?: (event: KeyboardEvent) => void;

  constructor(callbacks: OfficeSceneCallbacks = {}) {
    super('OfficeScene');
    this.callbacks = callbacks;
  }

  preload() {
    for (const key of CHAR_KEYS) {
      this.load.spritesheet(key, `./room-assets/pixel-pets/${key}.png`, {
        frameWidth: 16,
        frameHeight: 32,
      });
    }
  }

  create() {
    for (const key of CHAR_KEYS) {
      if (!this.textures.exists(key)) continue;
      this.anims.create({
        key: `${key}-walk-down`,
        frames: this.anims.generateFrameNumbers(key, { start: 0, end: 2 }),
        frameRate: 8,
        repeat: -1,
      });
      this.anims.create({
        key: `${key}-walk-up`,
        frames: this.anims.generateFrameNumbers(key, { start: 7, end: 9 }),
        frameRate: 8,
        repeat: -1,
      });
      this.anims.create({
        key: `${key}-walk-right`,
        frames: this.anims.generateFrameNumbers(key, { start: 14, end: 16 }),
        frameRate: 8,
        repeat: -1,
      });
    }

    this.drawOffice();
    this.buildNavGrid();
    this.setupCamera();
    this.setupInput();

    this.ready = true;
    if (this.pendingSync) {
      const { helpers, tasks } = this.pendingSync;
      this.pendingSync = null;
      this.syncAgents(helpers, tasks);
    }
  }

  // ═══════════════════════════════════════════
  //  导航网格:楼外全堵,房间墙留门,家具占格
  // ═══════════════════════════════════════════
  private blockRect(x: number, y: number, w: number, h: number) {
    const c0 = Math.max(0, Math.floor(x / CELL));
    const r0 = Math.max(0, Math.floor(y / CELL));
    const c1 = Math.min(GRID_W - 1, Math.floor((x + w - 1) / CELL));
    const r1 = Math.min(GRID_H - 1, Math.floor((y + h - 1) / CELL));
    for (let r = r0; r <= r1; r++) {
      for (let c = c0; c <= c1; c++) this.nav[r * GRID_W + c] = 1;
    }
  }

  private buildNavGrid() {
    // 默认全堵,再放开地板
    this.nav.fill(1);
    const fc0 = Math.ceil(FLOOR.x / CELL);
    const fr0 = Math.ceil(FLOOR.y / CELL);
    const fc1 = Math.floor((FLOOR.x + FLOOR.w) / CELL) - 1;
    const fr1 = Math.floor((FLOOR.y + FLOOR.h) / CELL) - 1;
    for (let r = fr0; r <= fr1; r++) {
      for (let c = fc0; c <= fc1; c++) this.nav[r * GRID_W + c] = 0;
    }

    // 会议室墙(底墙门口 168..216 留空)
    this.blockRect(40, 56, 200, 6); // 上
    this.blockRect(40, 56, 6, 150); // 左
    this.blockRect(234, 56, 6, 150); // 右
    this.blockRect(40, 200, 128, 6); // 下-左段
    this.blockRect(216, 200, 24, 6); // 下-右段

    // 协作区墙(左墙门口 166..202 留空)
    this.blockRect(400, 56, 190, 6); // 上
    this.blockRect(584, 56, 6, 150); // 右
    this.blockRect(400, 200, 190, 6); // 下
    this.blockRect(400, 56, 6, 110); // 左-上段

    // 咖啡区墙(左墙门口 360..400 留空)
    this.blockRect(400, 300, 176, 6); // 上
    this.blockRect(570, 300, 6, 176); // 右
    this.blockRect(400, 470, 176, 6); // 下
    this.blockRect(400, 300, 6, 60); // 左-上段
    this.blockRect(400, 400, 6, 76); // 左-下段

    // 家具
    this.blockRect(60, 48, 64, 26); // 白板
    this.blockRect(86, 96, 110, 56); // 会议长桌
    this.blockRect(270, 60, 36, 56); // 书架
    this.blockRect(330, 66, 30, 18); // 打印机
    this.blockRect(371, 88, 14, 16); // 盆栽
    this.blockRect(420, 86, 48, 28); // 站立桌1
    this.blockRect(510, 86, 48, 28); // 站立桌2
    this.blockRect(427, 157, 26, 26); // 懒人沙发1
    this.blockRect(477, 163, 26, 26); // 懒人沙发2
    this.blockRect(527, 155, 26, 26); // 懒人沙发3
    for (const ws of WORKSTATIONS) {
      this.blockRect(ws.desk.x, ws.desk.y, 56, 28); // 工位桌
    }
    this.blockRect(420, 320, 80, 30); // 咖啡吧台(含机器)
    this.blockRect(430, 400, 40, 30); // 零食小桌
    this.blockRect(543, 330, 16, 40); // 饮水机
  }

  private isWalkable(c: number, r: number): boolean {
    if (c < 0 || r < 0 || c >= GRID_W || r >= GRID_H) return false;
    return this.nav[r * GRID_W + c] === 0;
  }

  private cellOf(x: number, y: number): { c: number; r: number } {
    return {
      c: Phaser.Math.Clamp(Math.floor(x / CELL), 0, GRID_W - 1),
      r: Phaser.Math.Clamp(Math.floor(y / CELL), 0, GRID_H - 1),
    };
  }

  // 目标格被堵时,BFS 找最近可走格
  private nearestWalkable(c: number, r: number): { c: number; r: number } | null {
    if (this.isWalkable(c, r)) return { c, r };
    const visited = new Set<number>([r * GRID_W + c]);
    const queue: Array<[number, number]> = [[c, r]];
    let qi = 0;
    while (qi < queue.length && qi < 800) {
      const [cc, cr] = queue[qi++];
      for (const [dc, dr] of [[1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
        const nc = cc + dc;
        const nr = cr + dr;
        if (nc < 0 || nr < 0 || nc >= GRID_W || nr >= GRID_H) continue;
        const key = nr * GRID_W + nc;
        if (visited.has(key)) continue;
        if (this.isWalkable(nc, nr)) return { c: nc, r: nr };
        visited.add(key);
        queue.push([nc, nr]);
      }
    }
    return null;
  }

  // BFS 寻路 → 拐点 waypoint 列表(px)。找不到路时返回空。
  private findPath(sx: number, sy: number, tx: number, ty: number): Array<{ x: number; y: number }> {
    const startCell = this.cellOf(sx, sy);
    const start = this.nearestWalkable(startCell.c, startCell.r);
    const targetCell = this.cellOf(tx, ty);
    const target = this.nearestWalkable(targetCell.c, targetCell.r);
    if (!start || !target) return [];
    if (start.c === target.c && start.r === target.r) return [{ x: tx, y: ty }];

    const prev = new Int32Array(GRID_W * GRID_H).fill(-1);
    const startKey = start.r * GRID_W + start.c;
    const targetKey = target.r * GRID_W + target.c;
    prev[startKey] = startKey;
    const queue = new Int32Array(GRID_W * GRID_H);
    queue[0] = startKey;
    let head = 0;
    let tail = 1;
    let found = false;
    while (head < tail) {
      const key = queue[head++];
      if (key === targetKey) {
        found = true;
        break;
      }
      const c = key % GRID_W;
      const r = (key / GRID_W) | 0;
      for (const [dc, dr] of [[1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
        const nc = c + dc;
        const nr = r + dr;
        if (!this.isWalkable(nc, nr)) continue;
        const nkey = nr * GRID_W + nc;
        if (prev[nkey] !== -1) continue;
        prev[nkey] = key;
        queue[tail++] = nkey;
      }
    }
    if (!found) return [];

    // 回溯 + 只保留拐点
    const cells: Array<{ c: number; r: number }> = [];
    let key = targetKey;
    while (key !== startKey) {
      cells.push({ c: key % GRID_W, r: (key / GRID_W) | 0 });
      key = prev[key];
    }
    cells.reverse();
    const waypoints: Array<{ x: number; y: number }> = [];
    for (let i = 0; i < cells.length; i++) {
      const cur = cells[i];
      const nxt = cells[i + 1];
      const prv = i === 0 ? this.cellOf(sx, sy) : cells[i - 1];
      if (!nxt) break;
      const dirIn = { c: cur.c - prv.c, r: cur.r - prv.r };
      const dirOut = { c: nxt.c - cur.c, r: nxt.r - cur.r };
      if (dirIn.c !== dirOut.c || dirIn.r !== dirOut.r) {
        waypoints.push({ x: cur.c * CELL + CELL / 2, y: cur.r * CELL + CELL / 2 });
      }
    }
    // 终点用精确坐标(若目标格可走),否则用最近可走格中心
    if (this.isWalkable(targetCell.c, targetCell.r)) {
      waypoints.push({ x: tx, y: ty });
    } else {
      waypoints.push({ x: target.c * CELL + CELL / 2, y: target.r * CELL + CELL / 2 });
    }
    return waypoints;
  }

  // 独立图件:depth = 底边 y,参与和桌宠的 y 排序遮挡
  private piece(depthY: number): Phaser.GameObjects.Graphics {
    const g = this.add.graphics();
    g.setDepth(depthY);
    return g;
  }

  // ═══════════════════════════════════════════
  //  静态场景:一栋连贯的像素办公室
  //  上排:会议室 | 书架打印角 | 协作区
  //  下排:工位区 | 中央走廊(入口) | 咖啡休息区
  //  地面(depth 0) / 家具(depth=底边y) 分层
  // ═══════════════════════════════════════════
  private drawOffice() {
    // —— 地面层(depth 0):背景、墙、地板、地毯、门、网格、迎宾垫 ——
    const g = this.add.graphics();
    g.setDepth(0);

    g.fillStyle(0x14162a, 1);
    g.fillRect(0, 0, WORLD_W, WORLD_H);
    // 外墙(顶部有立面厚度)
    g.fillStyle(0x23243a, 1);
    g.fillRect(FLOOR.x - 8, FLOOR.y - 24, FLOOR.w + 16, FLOOR.h + 32);
    g.fillStyle(0x2e3048, 1);
    g.fillRect(FLOOR.x - 8, FLOOR.y - 24, FLOOR.w + 16, 20);
    // 地板
    g.fillStyle(0x33334a, 1);
    g.fillRect(FLOOR.x, FLOOR.y, FLOOR.w, FLOOR.h);
    // 下墙门口(入口豁口)
    g.fillStyle(0x14162a, 1);
    g.fillRect(300, FLOOR.y + FLOOR.h, 48, 8);
    g.fillStyle(0x3d3d58, 1);
    g.fillRect(300, FLOOR.y + FLOOR.h - 4, 48, 4);

    // 会议室地毯 + 墙线 + 门
    g.fillStyle(0x352a45, 1);
    g.fillRect(40, 56, 200, 150);
    g.lineStyle(3, 0x6c5ce7, 0.9);
    g.strokeRect(40, 56, 200, 150);
    g.fillStyle(0x33334a, 1);
    g.fillRect(168, 202, 48, 8);

    // 协作区地毯 + 墙线 + 门
    g.fillStyle(0x3d3025, 1);
    g.fillRect(400, 56, 190, 150);
    g.lineStyle(3, 0xe17055, 0.9);
    g.strokeRect(400, 56, 190, 150);
    g.fillStyle(0x33334a, 1);
    g.fillRect(396, 166, 8, 36);

    // 工位区地毯
    g.fillStyle(0x30314a, 1);
    g.fillRect(48, 238, 264, 234);
    g.lineStyle(2, 0x51537a, 0.5);
    g.strokeRect(48, 238, 264, 234);

    // 咖啡区棋盘格 + 墙线 + 门
    for (let tx = 0; tx < 11; tx++) {
      for (let ty = 0; ty < 11; ty++) {
        g.fillStyle((tx + ty) % 2 === 0 ? 0x2a3a2a : 0x253025, 1);
        g.fillRect(400 + tx * 16, 300 + ty * 16, 16, 16);
      }
    }
    g.lineStyle(2, 0x00b894, 0.7);
    g.strokeRect(400, 300, 176, 176);
    g.fillStyle(0x33334a, 1);
    g.fillRect(396, 360, 8, 40);

    // 入口迎宾垫
    g.fillStyle(0x6c5ce7, 0.15);
    g.fillRect(294, 436, 60, 52);
    g.lineStyle(1, 0x6c5ce7, 0.3);
    g.strokeRect(294, 436, 60, 52);

    // 淡网格(只铺地板)
    g.lineStyle(1, 0x444466, 0.12);
    g.beginPath();
    for (let i = FLOOR.x; i <= FLOOR.x + FLOOR.w; i += 16) {
      g.moveTo(i, FLOOR.y).lineTo(i, FLOOR.y + FLOOR.h);
    }
    for (let i = FLOOR.y; i <= FLOOR.y + FLOOR.h; i += 16) {
      g.moveTo(FLOOR.x, i).lineTo(FLOOR.x + FLOOR.w, i);
    }
    g.strokePath();

    // 区域标签(贴地,始终在人物下面)
    this.add.text(140, 70, '🏢 会议室', { fontSize: '10px', color: '#b8a9d4' }).setOrigin(0.5).setDepth(1);
    this.add.text(495, 70, '💡 协作区', { fontSize: '10px', color: '#e8a87c' }).setOrigin(0.5).setDepth(1);
    this.add.text(180, 230, '💻 工位区', { fontSize: '10px', color: '#9fa8d6' }).setOrigin(0.5).setDepth(1);
    this.add.text(488, 314, '☕ 咖啡休息区', { fontSize: '10px', color: '#7fcdaa' }).setOrigin(0.5).setDepth(1);
    this.add.text(324, 462, '🚪', { fontSize: '10px' }).setOrigin(0.5).setDepth(1);

    // —— 家具层:每件独立 depth = 底边 y ——

    // 白板(挂墙,底边 74)
    {
      const p = this.piece(74);
      p.fillStyle(0xdfe6e9, 1);
      p.fillRect(60, 48, 64, 26);
      p.lineStyle(2, 0x636e72, 1);
      p.strokeRect(60, 48, 64, 26);
      p.lineStyle(1, 0x0984e3, 0.6);
      p.beginPath();
      p.moveTo(66, 58); p.lineTo(82, 54); p.lineTo(97, 62); p.lineTo(112, 56);
      p.strokePath();
      p.lineStyle(1, 0xd63031, 0.6);
      p.beginPath();
      p.moveTo(66, 66); p.lineTo(87, 70); p.lineTo(107, 64);
      p.strokePath();
    }

    // 会议室长桌(底边 152)
    {
      const p = this.piece(152);
      p.fillStyle(0x6d4c2e, 1);
      p.fillRect(86, 96, 110, 56);
      p.fillStyle(0x7d5c3e, 1);
      p.fillRect(90, 100, 102, 48);
    }
    // 会议室椅子(各自底边)
    const meetingChairs = [
      [100, 88], [136, 88], [172, 88],
      [100, 160], [136, 160], [172, 160],
      [78, 110], [78, 138],
      [204, 110], [204, 138],
    ];
    meetingChairs.forEach(([cx, cy]) => {
      const p = this.piece(cy + 6);
      p.fillStyle(0x4a4a6a, 1);
      p.fillCircle(cx, cy, 6);
      p.fillStyle(0x5a5a7a, 1);
      p.fillCircle(cx, cy, 4);
    });

    // 书架(底边 116)
    {
      const p = this.piece(116);
      p.fillStyle(0x6d4c2e, 1);
      p.fillRect(270, 60, 36, 56);
      const bookColors = [0xfdcb6e, 0x0984e3, 0xe17055, 0x00b894, 0x6c5ce7, 0xd63031];
      for (let b = 0; b < 6; b++) {
        p.fillStyle(bookColors[b], 1);
        p.fillRect(274 + b * 5, 74, 4, 14);
      }
      for (let b = 0; b < 5; b++) {
        p.fillStyle(bookColors[b + 1], 1);
        p.fillRect(274 + b * 6, 94, 4, 14);
      }
    }
    // 打印机(底边 84)
    {
      const p = this.piece(84);
      p.fillStyle(0xdfe6e9, 1);
      p.fillRect(330, 66, 30, 18);
      p.fillStyle(0xb2bec3, 1);
      p.fillRect(332, 68, 26, 10);
      p.fillStyle(0x2d3436, 1);
      p.fillRect(335, 81, 6, 2);
      this.add.text(345, 92, '🖨️', { fontSize: '8px' }).setOrigin(0.5).setDepth(84);
    }
    // 盆栽(底边 104)
    {
      const p = this.piece(104);
      p.fillStyle(0x8b4513, 1);
      p.fillRect(371, 96, 10, 8);
      p.fillStyle(0x27ae60, 1);
      p.fillCircle(376, 90, 6);
      p.fillStyle(0x2ecc71, 1);
      p.fillCircle(373, 88, 4);
      p.fillCircle(380, 89, 4);
    }

    // 协作区站立桌 + 笔记本(底边 114)
    const drawStandingDesk = (x: number) => {
      const p = this.piece(114);
      p.fillStyle(0x5a3e28, 1);
      p.fillRect(x, 86, 48, 28);
      p.fillStyle(0x6a4e38, 1);
      p.fillRect(x + 2, 88, 44, 24);
      p.fillStyle(0x636e72, 1);
      p.fillRect(x + 12, 92, 16, 10);
      p.fillStyle(0x2d3436, 1);
      p.fillRect(x + 13, 93, 14, 8);
      p.fillStyle(0x636e72, 1);
      p.fillRect(x + 11, 102, 18, 3);
    };
    drawStandingDesk(420);
    drawStandingDesk(510);
    // 懒人沙发(各自底边)
    ([[440, 170, 0xe17055], [490, 176, 0xfdcb6e], [540, 168, 0x6c5ce7]] as const).forEach(
      ([cx, cy, color]) => {
        const p = this.piece(cy + 13);
        p.fillStyle(color, 0.6);
        p.fillCircle(cx, cy, 13);
      },
    );

    // 工位(桌一件、椅一件,各自底边)
    WORKSTATIONS.forEach((ws) => {
      const { x, y } = ws.desk;
      const desk = this.piece(y + 28);
      desk.fillStyle(0x5a3e28, 1);
      desk.fillRect(x, y, 56, 28);
      desk.fillStyle(0x6d4c2e, 1);
      desk.fillRect(x + 2, y + 2, 52, 24);
      // 显示器
      desk.fillStyle(0x2d3436, 1);
      desk.fillRect(x + 6, y + 3, 22, 14);
      desk.fillStyle(0x636e72, 1);
      desk.fillRect(x + 14, y + 17, 10, 3);
      desk.fillRect(x + 10, y + 20, 18, 2);
      // 键盘 + 鼠标
      desk.fillStyle(0xb2bec3, 1);
      desk.fillRect(x + 6, y + 22, 18, 4);
      desk.fillRect(x + 28, y + 22, 5, 4);
      // 便签
      desk.fillStyle(0xffeaa7, 1);
      desk.fillRect(x + 36, y + 6, 12, 16);
      desk.lineStyle(1, 0xfdcb6e, 0.8);
      desk.beginPath();
      desk.moveTo(x + 38, y + 10); desk.lineTo(x + 46, y + 10);
      desk.moveTo(x + 38, y + 14); desk.lineTo(x + 46, y + 14);
      desk.moveTo(x + 38, y + 18); desk.lineTo(x + 44, y + 18);
      desk.strokePath();
      // 笔 + 咖啡杯
      desk.fillStyle(0x0984e3, 1);
      desk.fillRect(x + 50, y + 8, 2, 12);
      desk.fillStyle(0xd63031, 1);
      desk.fillCircle(x + 37, y + 24, 3);
      desk.fillStyle(0x2d3436, 1);
      desk.fillCircle(x + 37, y + 24, 1.5);
      // 办公椅(独立件,底边 y+46)
      const chair = this.piece(y + 46);
      chair.fillStyle(0x2d3436, 1);
      chair.fillCircle(x + 22, y + 38, 8);
      chair.fillStyle(0x4a4a6a, 1);
      chair.fillCircle(x + 22, y + 38, 6);

      const glow = this.add.rectangle(x + 8 + 9, y + 5 + 5, 18, 10, 0x74b9ff, 1);
      glow.setVisible(false);
      glow.setDepth(y + 28.5);
      this.deskGlows.push(glow);
      const label = this.add
        .text(x + 28, y - 6, '💻 空位', { fontSize: '8px', color: '#a0a0c0' })
        .setOrigin(0.5)
        .setDepth(y + 28.5);
      this.deskLabels.push(label);
    });

    // 咖啡吧台 + 咖啡机 + 微波炉(底边 350)
    {
      const p = this.piece(350);
      p.fillStyle(0x5a3e28, 1);
      p.fillRect(420, 330, 80, 20);
      p.fillStyle(0x6d4c2e, 1);
      p.fillRect(422, 332, 76, 16);
      p.fillStyle(0x2d3436, 1);
      p.fillRect(430, 320, 20, 24);
      p.fillStyle(0x636e72, 1);
      p.fillRect(432, 322, 16, 12);
      p.fillStyle(0xd63031, 1);
      p.fillCircle(440, 340, 2);
      p.fillStyle(0xdfe6e9, 1);
      p.fillRect(460, 322, 20, 16);
      p.fillStyle(0x2d3436, 1);
      p.fillRect(462, 324, 12, 12);
      p.fillStyle(0x00b894, 1);
      p.fillRect(477, 326, 2, 2);
    }
    // 零食小桌 + 果盘(底边 430)
    {
      const p = this.piece(430);
      p.fillStyle(0x5a3e28, 1);
      p.fillRect(430, 400, 40, 30);
      p.fillStyle(0x6d4c2e, 1);
      p.fillRect(432, 402, 36, 26);
      p.fillStyle(0xfdcb6e, 1);
      p.fillCircle(442, 412, 4);
      p.fillStyle(0xe17055, 1);
      p.fillCircle(450, 410, 3);
      p.fillStyle(0x00b894, 1);
      p.fillCircle(458, 414, 4);
    }
    // 小桌椅子(各自底边)
    ([[425, 405], [425, 420], [475, 405], [475, 420]] as const).forEach(([cx, cy]) => {
      const p = this.piece(cy + 5);
      p.fillStyle(0x4a4a6a, 1);
      p.fillCircle(cx, cy, 5);
    });
    // 饮水机(底边 370)
    {
      const p = this.piece(370);
      p.fillStyle(0x74b9ff, 0.6);
      p.fillRect(545, 330, 12, 24);
      p.fillStyle(0xdfe6e9, 1);
      p.fillRect(543, 354, 16, 16);
      p.fillStyle(0x74b9ff, 0.4);
      p.fillRect(547, 332, 8, 16);
      this.add.text(551, 374, '💧', { fontSize: '8px' }).setOrigin(0.5).setDepth(370);
    }
  }

  // 默认镜头正好装下整个办公室;用户手动缩放/拖动后不再自动改。
  private fitCamera() {
    const cam = this.cameras.main;
    const fit = Math.min(this.scale.width / WORLD_W, this.scale.height / WORLD_H);
    cam.setZoom(Phaser.Math.Clamp(fit, 0.8, 3));
    cam.centerOn(WORLD_W / 2, WORLD_H / 2);
  }

  private setupCamera() {
    const cam = this.cameras.main;
    cam.setBackgroundColor('#14162a');
    // 边界留 80px 余量,放大后上下左右都有平移空间
    cam.setBounds(-80, -80, WORLD_W + 160, WORLD_H + 160);
    this.fitCamera();
    this.scale.on('resize', () => {
      if (!this.userZoomed) this.fitCamera();
    });
  }

  private setupInput() {
    if (this.input.keyboard) {
      this.cursors = this.input.keyboard.createCursorKeys();
    }

    this.input.on(
      'wheel',
      (_p: Phaser.Input.Pointer, _o: unknown, _dx: number, deltaY: number) => {
        this.userZoomed = true;
        const nextZoom = Phaser.Math.Clamp(this.cameras.main.zoom - deltaY * 0.001, 0.8, 3);
        this.cameras.main.setZoom(nextZoom);
      },
    );

    // 鼠标拖拽平移(没点到桌宠时);拖动距离小视为点击 → 取消选中
    this.input.on('pointerdown', (_pointer: Phaser.Input.Pointer, objects: unknown[]) => {
      if (objects.length === 0) {
        this.dragPanning = true;
        this.dragMoved = 0;
      }
    });
    this.input.on('pointermove', (pointer: Phaser.Input.Pointer) => {
      if (!this.dragPanning || !pointer.isDown) return;
      const cam = this.cameras.main;
      const dx = pointer.x - pointer.prevPosition.x;
      const dy = pointer.y - pointer.prevPosition.y;
      this.dragMoved += Math.abs(dx) + Math.abs(dy);
      if (this.dragMoved > 4) {
        this.userZoomed = true;
        this.followTarget = null;
        cam.scrollX -= dx / cam.zoom;
        cam.scrollY -= dy / cam.zoom;
      }
    });
    this.input.on('pointerup', () => {
      if (this.dragPanning && this.dragMoved <= 4) {
        // 原地点击空白处:取消跟随和选中
        this.clearFollow();
        this.callbacks.onAgentSelect?.(null);
      }
      this.dragPanning = false;
    });

    const toMoveDirection = (event: KeyboardEvent): 'left' | 'right' | 'up' | 'down' | null => {
      const key = (event.key || '').toLowerCase();
      if (key === 'arrowleft' || key === 'a') return 'left';
      if (key === 'arrowright' || key === 'd') return 'right';
      if (key === 'arrowup' || key === 'w') return 'up';
      if (key === 'arrowdown' || key === 's') return 'down';
      return null;
    };
    this.keyDownHandler = (event: KeyboardEvent) => {
      const dir = toMoveDirection(event);
      if (!dir) return;
      const active = document.activeElement as HTMLElement | null;
      const isEditable =
        active?.tagName === 'INPUT' || active?.tagName === 'TEXTAREA' || active?.isContentEditable;
      if (isEditable) return;
      this.heldMoveKeys.add(dir);
      event.preventDefault();
    };
    this.keyUpHandler = (event: KeyboardEvent) => {
      const dir = toMoveDirection(event);
      if (dir) this.heldMoveKeys.delete(dir);
    };
    window.addEventListener('keydown', this.keyDownHandler, { capture: true });
    window.addEventListener('keyup', this.keyUpHandler, { capture: true });
    this.events.once(Phaser.Scenes.Events.SHUTDOWN, () => {
      if (this.keyDownHandler) window.removeEventListener('keydown', this.keyDownHandler, true);
      if (this.keyUpHandler) window.removeEventListener('keyup', this.keyUpHandler, true);
      this.heldMoveKeys.clear();
    });
  }

  // ═══════════════════════════════════════════
  //  状态驱动走位:snapshot → 每只桌宠的目标区 + 动作
  // ═══════════════════════════════════════════
  syncAgents(helpers: Helper[], tasks: Task[]) {
    if (!this.ready) {
      this.pendingSync = { helpers, tasks };
      return;
    }

    const running = tasks.filter((t) => t.running);
    const helperRunningTask = new Map<string, Task>();
    for (const task of running) {
      for (const member of task.linkedMembers || []) {
        if (!helperRunningTask.has(member.id)) helperRunningTask.set(member.id, task);
      }
    }
    const helperHasAnyTask = new Set<string>();
    for (const task of tasks) {
      for (const member of task.linkedMembers || []) helperHasAnyTask.add(member.id);
    }

    let meetingSeatIdx = 0;
    const seen = new Set<string>();

    helpers.forEach((helper, index) => {
      seen.add(helper.id);
      const visual = this.ensureAgent(helper, index);
      const station = WORKSTATIONS[index % WORKSTATIONS.length];
      const runningTask = helperRunningTask.get(helper.id);

      let action: AgentAction;
      let target: { x: number; y: number };
      if (runningTask && (runningTask.linkedMembers || []).length >= 2) {
        action = 'talk';
        target = MEETING_SEATS[meetingSeatIdx % MEETING_SEATS.length];
        meetingSeatIdx += 1;
      } else if (runningTask) {
        action = 'work';
        target = station.chair;
      } else if (helperHasAnyTask.has(helper.id)) {
        action = 'idle';
        target = { x: station.chair.x + 18, y: station.chair.y + 6 };
      } else {
        action = 'idle';
        target = visual.target && this.isLoungeSpot(visual.target)
          ? visual.target // 已在漫游,别打断
          : LOUNGE_SPOTS[index % LOUNGE_SPOTS.length];
      }

      const stationIdx = index % WORKSTATIONS.length;
      if (index < WORKSTATIONS.length) {
        this.deskLabels[stationIdx]?.setText(`💻 ${helper.name.slice(0, 6)}`);
        this.deskGlows[stationIdx]?.setVisible(action === 'work');
      }

      this.setAgentGoal(visual, target, action);
    });

    for (const [id, visual] of this.agents) {
      if (!seen.has(id)) {
        visual.walkSeq += 1;
        visual.moveTween?.stop();
        visual.container.destroy();
        this.agents.delete(id);
        if (this.followTarget === visual.container) this.followTarget = null;
      }
    }
    for (let i = helpers.length; i < WORKSTATIONS.length; i++) {
      this.deskLabels[i]?.setText('💻 空位');
      this.deskGlows[i]?.setVisible(false);
    }
  }

  private isLoungeSpot(p: { x: number; y: number }): boolean {
    return LOUNGE_SPOTS.some((s) => s.x === p.x && s.y === p.y);
  }

  private ensureAgent(helper: Helper, index: number): AgentVisual {
    const existing = this.agents.get(helper.id);
    if (existing) {
      existing.label.setText(helper.name.slice(0, 8));
      return existing;
    }

    const charKey = CHAR_KEYS[index % CHAR_KEYS.length];
    // 从入口进场,错开一点避免重叠
    const spawn = { x: ENTRANCE.x + (index % 3) * 14 - 14, y: ENTRANCE.y };
    const container = this.add.container(spawn.x, spawn.y);
    container.setDepth(spawn.y);

    let sprite: Phaser.GameObjects.Sprite;
    if (this.textures.exists(charKey)) {
      sprite = this.add.sprite(0, -8, charKey, 0);
    } else {
      sprite = this.add.sprite(0, -8, '__DEFAULT');
      sprite.setDisplaySize(16, 32);
    }

    const emote = this.add.text(8, -26, '', { fontSize: '12px' }).setOrigin(0.5);
    emote.setVisible(false);

    const label = this.add
      .text(0, 16, helper.name.slice(0, 8), {
        fontSize: '10px',
        color: '#ffffff',
        backgroundColor: '#00000088',
        padding: { x: 2, y: 1 },
      })
      .setOrigin(0.5, 0);

    const focusRing = this.add.graphics();
    focusRing.lineStyle(1, 0x6c5ce7, 0.8);
    focusRing.strokeCircle(0, 0, 14);
    focusRing.setVisible(false);

    container.add([focusRing, sprite, emote, label]);
    container.setSize(32, 48);
    container.setInteractive();

    container.on('pointerdown', () => {
      if (this.followTarget === container) {
        this.clearFollow();
        this.callbacks.onAgentSelect?.(null);
      } else {
        this.clearFollow();
        this.followTarget = container;
        focusRing.setVisible(true);
        this.callbacks.onAgentSelect?.(helper.id);
      }
    });

    const visual: AgentVisual = {
      container,
      sprite,
      label,
      emote,
      focusRing,
      charKey,
      action: 'idle',
      target: null,
      walkSeq: 0,
      wanderAt: 0,
    };
    this.agents.set(helper.id, visual);
    return visual;
  }

  private clearFollow() {
    if (this.followTarget) {
      const ring = this.followTarget.getAt(0) as Phaser.GameObjects.Graphics;
      ring?.setVisible(false);
    }
    this.followTarget = null;
  }

  private setAgentGoal(visual: AgentVisual, target: { x: number; y: number }, action: AgentAction) {
    const already =
      visual.target && visual.target.x === target.x && visual.target.y === target.y;
    if (already && visual.action === action) return;
    visual.action = action;
    visual.target = target;
    this.walkTo(visual, target, () => {
      this.showEmote(visual, EMOTES[action]);
    });
  }

  // 沿导航网格寻路行走:逐个 waypoint tween,按段方向切动画。
  private walkTo(visual: AgentVisual, target: { x: number; y: number }, onArrive?: () => void) {
    visual.walkSeq += 1;
    const seq = visual.walkSeq;
    visual.moveTween?.stop();
    const c = visual.container;

    let waypoints = this.findPath(c.x, c.y, target.x, target.y);
    if (!waypoints.length) {
      // 找不到路(不应发生):原地不动,直接结束
      this.stopWalkAnim(visual);
      onArrive?.();
      return;
    }
    if (
      waypoints.length === 1 &&
      Math.abs(waypoints[0].x - c.x) < 2 &&
      Math.abs(waypoints[0].y - c.y) < 2
    ) {
      this.stopWalkAnim(visual);
      onArrive?.();
      return;
    }
    this.showEmote(visual, EMOTES.move);

    const speed = 60; // px/s
    const step = (i: number) => {
      if (seq !== visual.walkSeq) return; // 新目标已接管
      if (i >= waypoints.length) {
        this.stopWalkAnim(visual);
        onArrive?.();
        return;
      }
      const wp = waypoints[i];
      const dx = wp.x - c.x;
      const dy = wp.y - c.y;
      const dist = Math.hypot(dx, dy);
      if (dist < 1) {
        step(i + 1);
        return;
      }
      const s = visual.sprite;
      if (this.textures.exists(visual.charKey)) {
        if (Math.abs(dx) >= Math.abs(dy)) {
          s.play(`${visual.charKey}-walk-right`, true);
          s.setFlipX(dx < 0);
        } else {
          s.setFlipX(false);
          s.play(`${visual.charKey}-walk-${dy > 0 ? 'down' : 'up'}`, true);
        }
      }
      visual.moveTween = this.tweens.add({
        targets: c,
        x: wp.x,
        y: wp.y,
        duration: (dist / speed) * 1000,
        onComplete: () => step(i + 1),
      });
    };
    step(0);
  }

  private stopWalkAnim(visual: AgentVisual) {
    if (this.textures.exists(visual.charKey)) {
      visual.sprite.stop();
      visual.sprite.setFrame(0);
      visual.sprite.setFlipX(false);
    }
  }

  private showEmote(visual: AgentVisual, emoji: string) {
    if (!emoji) return;
    visual.emote.setText(emoji);
    visual.emote.setVisible(true);
    this.time.delayedCall(3000, () => {
      if (visual.action === 'idle' || visual.action === 'move') {
        visual.emote.setVisible(false);
      }
    });
  }

  update(time: number) {
    // 空闲桌宠在休息区漫游:每 4~8 秒换个点
    for (const visual of this.agents.values()) {
      const isLounging =
        visual.action === 'idle' && visual.target && this.isLoungeSpot(visual.target);
      if (isLounging && time > visual.wanderAt) {
        visual.wanderAt = time + Phaser.Math.Between(4000, 8000);
        const next = LOUNGE_SPOTS[Phaser.Math.Between(0, LOUNGE_SPOTS.length - 1)];
        visual.target = next;
        this.walkTo(visual, next, () => this.showEmote(visual, EMOTES.idle));
      }
      // depth = 脚下 y,和家具同一坐标系,近处遮远处
      visual.container.setDepth(visual.container.y);
    }

    // 相机:手动平移优先,其次跟随
    const cam = this.cameras.main;
    const speed = 5;
    const manualPan =
      this.heldMoveKeys.size > 0 ||
      Boolean(this.cursors?.left.isDown) ||
      Boolean(this.cursors?.right.isDown) ||
      Boolean(this.cursors?.up.isDown) ||
      Boolean(this.cursors?.down.isDown);
    if (manualPan) {
      this.followTarget = null;
      if (this.cursors?.left.isDown || this.heldMoveKeys.has('left')) cam.scrollX -= speed;
      if (this.cursors?.right.isDown || this.heldMoveKeys.has('right')) cam.scrollX += speed;
      if (this.cursors?.up.isDown || this.heldMoveKeys.has('up')) cam.scrollY -= speed;
      if (this.cursors?.down.isDown || this.heldMoveKeys.has('down')) cam.scrollY += speed;
    }
    if (this.followTarget && !manualPan) {
      const targetX = this.followTarget.x - cam.width / (2 * cam.zoom);
      const targetY = this.followTarget.y - cam.height / (2 * cam.zoom);
      cam.scrollX += (targetX - cam.scrollX) * 0.08;
      cam.scrollY += (targetY - cam.scrollY) * 0.08;
    }
  }
}

export function setupPhaser(
  parent: HTMLElement,
  callbacks: OfficeSceneCallbacks = {},
): { game: Phaser.Game; scene: OfficeScene } {
  const scene = new OfficeScene(callbacks);
  const game = new Phaser.Game({
    type: Phaser.AUTO,
    parent,
    scene: [scene],
    pixelArt: true,
    backgroundColor: '#14162a',
    scale: {
      mode: Phaser.Scale.RESIZE,
      width: '100%',
      height: '100%',
    },
    input: {
      keyboard: { capture: [] },
    },
  });
  return { game, scene };
}
