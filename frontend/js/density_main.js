import { parseStamp } from "./chart.js";
import { shortTime } from "./format.js";

/**
 * 第五页：烟密度主线的房次曲线台。
 * 只画主探（probe_id=主探, official=1）的烟密度一条主线，
 * 并把 R-2401 第九拍（07:40）的断点空桩位置单独标出；
 * 补测经影子匣原子升正后，该拍会以正式点出现在主线上、断点红标消失。
 */
export const DensityMainDesk = {
  props: ["detail", "curves"],
  computed: {
    chart() {
      const empty = { width: 860, height: 300, empty: true, path: "", dots: [], band: null, grid: [], gapMarks: [], ticks: [] };
      const points = this.curves?.points || [];
      if (!points.length) return empty;
      const width = 860;
      const height = 300;
      const padL = 48;
      const padR = 24;
      const padT = 18;
      const padB = 30;
      const innerW = width - padL - padR;
      const innerH = height - padT - padB;
      const max = 40;
      const times = points.map((p) => parseStamp(p.sampled_at));
      const start = times[0];
      const end = times[times.length - 1];
      const span = Math.max(end - start, 1);
      const xOf = (moment) => padL + ((moment - start) / span) * innerW;
      const yOf = (value) => padT + (1 - Number(value) / max) * innerH;

      const path = points
        .map((point, index) => `${index === 0 ? "M" : "L"}${xOf(times[index]).toFixed(1)} ${yOf(point.density).toFixed(1)}`)
        .join(" ");
      const dots = points.map((point, index) => ({
        x: xOf(times[index]),
        y: yOf(point.density),
        density: point.density,
        time: shortTime(point.sampled_at),
        gapFill: false,
      }));

      const target = this.curves?.target_density;
      let band = null;
      if (target && target.lo !== undefined) {
        const yTop = yOf(target.hi);
        const yBot = yOf(target.lo);
        band = { x: padL, y: Math.min(yTop, yBot), w: innerW, h: Math.abs(yBot - yTop) };
      }

      const grid = [];
      const ticks = [];
      for (let step = 0; step <= 4; step += 1) {
        const y = padT + (innerH * step) / 4;
        grid.push({ x1: padL, y1: y, x2: width - padR, y2: y });
        ticks.push({ y: y + 4, value: Math.round(max * (1 - step / 4)) });
      }

      // 断点空桩：gap.after 是断点前一点，补一个节拍就是缺失的第九拍时刻
      const cadenceMs = (this.curves?.cadence_minutes || 20) * 60000;
      const gapMarks = (this.curves?.gaps || []).map((gap) => {
        const missingAt = parseStamp(gap.after) + cadenceMs;
        return { x: xOf(missingAt), after: shortTime(gap.after), before: shortTime(gap.before), minutes: gap.minutes };
      });
      // 若断点已被升正补齐，gaps 为空，但我们仍可从侧栏状态之外无法得知旧空桩；
      // 此时曲线连续，不画空桩标。

      return { width, height, empty: false, path, dots, band, grid, ticks, gapMarks, xOfY: yOf };
    },
    beatRows() {
      const points = this.curves?.points || [];
      const rows = points.map((p) => ({ time: shortTime(p.sampled_at), sampled_at: p.sampled_at, density: p.density, humidity: p.humidity, missing: false }));
      const gaps = this.curves?.gaps || [];
      gaps.forEach((gap) => {
        const cadenceMs = (this.curves?.cadence_minutes || 20) * 60000;
        const missing = new Date(parseStamp(gap.after) + cadenceMs);
        const pad = (n) => String(n).padStart(2, "0");
        const text = `${missing.getUTCMonth() + 1}-${pad(missing.getUTCDate())} ${pad(missing.getUTCHours())}:${pad(missing.getUTCMinutes())}`;
        rows.push({ time: text, sampled_at: `${gap.after.slice(0, 10)}T${pad(missing.getUTCHours())}:${pad(missing.getUTCMinutes())}:00`, density: null, humidity: null, missing: true });
      });
      rows.sort((a, b) => (a.sampled_at < b.sampled_at ? -1 : 1));
      return rows;
    },
  },
  methods: { shortTime },
  template: `
    <section class="density-main-page" v-if="detail && curves">
      <div class="chart-panel">
        <div class="chart-head">
          <div>
            <strong>{{ detail.run_code }} · 烟密度主线</strong>
            <span>{{ detail.room_name }} · {{ detail.batch_label }} · 主探正式点</span>
          </div>
          <div class="legend">
            <i class="swatch density"></i><span>烟密度主线</span>
            <i class="swatch gap"></i><span>断点空桩</span>
          </div>
        </div>
        <svg class="curve-svg density-only-svg" :viewBox="'0 0 ' + chart.width + ' ' + chart.height">
          <rect v-if="chart.band" class="band" :x="chart.band.x" :y="chart.band.y" :width="chart.band.w" :height="chart.band.h" />
          <line v-for="(g, idx) in chart.grid" :key="'dg' + idx" class="grid-line" :x1="g.x1" :y1="g.y1" :x2="g.x2" :y2="g.y2" />
          <text v-for="(t, idx) in chart.ticks" :key="'dt' + idx" class="tick density" x="8" :y="t.y">{{ t.value }}</text>
          <line
            v-for="(mark, idx) in chart.gapMarks"
            :key="'dm' + idx"
            class="gap-marker"
            :x1="mark.x" :y1="18" :x2="mark.x" :y2="chart.height - 30"
          />
          <path class="line-density" :d="chart.path" />
          <g v-for="(dot, idx) in chart.dots" :key="'dd' + idx">
            <circle class="density-dot" :cx="dot.x" :cy="dot.y" r="3.4" />
            <title>{{ dot.time }} 烟密度 {{ dot.density }}</title>
          </g>
          <g v-for="(mark, idx) in chart.gapMarks" :key="'dgmark' + idx">
            <circle class="gap-hole" :cx="mark.x" :cy="chart.height - 30" r="5" />
            <text class="gap-label" :x="mark.x" :y="chart.height - 8" text-anchor="middle">第九拍空</text>
          </g>
        </svg>
        <p class="chart-caption">
          烟密度主线只认主探正式点；暖色带是目标烟密度 {{ detail.target_density_lo }}~{{ detail.target_density_hi }}。
          <template v-if="chart.gapMarks.length">
            红标处是第九拍断点空桩（{{ chart.gapMarks[0].after }} 与 {{ chart.gapMarks[0].before }} 之间，缺一个 {{ curves.cadence_minutes }} 分钟节拍）：
            班末均值禁止填平，补测须经断点侧栏乙路线入影子匣再原子升正。
          </template>
          <template v-else>
            主线节拍连续，断点已由影子匣补测原子升正（或本房次本就无断点）。
            只读班末均值 {{ curves.shift_mean ? curves.shift_mean.density : '—' }} 不入库。
          </template>
        </p>
      </div>

      <div class="band-row num">
        <span>正式点 {{ curves.points.length }}</span>
        <span>烟密度 欠带 {{ curves.density_band['欠带'] }} · 带内 {{ curves.density_band['带内'] }} · 越带 {{ curves.density_band['越带'] }}</span>
        <span v-if="curves.shift_mean">只读班末均值 {{ curves.shift_mean.density }}（禁用填洞）</span>
      </div>

      <div class="beat-table-wrap">
        <table class="beat-table">
          <thead>
            <tr><th>节拍时刻</th><th>烟密度</th><th>湿度</th><th>账位</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in beatRows" :key="row.sampled_at + (row.missing ? '-gap' : '')" :class="{ 'beat-gap': row.missing }">
              <td class="num">{{ row.time }}</td>
              <td class="num">{{ row.missing ? '—' : row.density }}</td>
              <td class="num">{{ row.missing ? '—' : row.humidity }}</td>
              <td>{{ row.missing ? '断点空桩（双空，待补测升正）' : '主探正式点' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
    <p v-else class="wait">正在铺烟密度主线</p>
  `,
};
