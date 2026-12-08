import { request } from "./api.js";
import { shortTime } from "./format.js";

/**
 * smokedry-05 断点侧栏：
 * - 顶部是工单指定的五页导航（房次曲线台 / 挂杆热力 / 登录 / 风味抽检 /
 *   烟密度主线的房次曲线台）；
 * - 中部沿断点通读四本账：断点空桩、曲线册正式点、影子匣草案、互斥牌；
 * - 甲路线只做「班末均值尝试 → 整笔撤销」；乙路线做「草案入匣 → 补测登记
 *   → 原子升正」，两路不混用。
 */

export const GAP_PAGES = [
  { id: "curve", label: "房次曲线台" },
  { id: "rods", label: "挂杆热力" },
  { id: "login", label: "登录" },
  { id: "flavor", label: "风味抽检" },
  { id: "density_main", label: "烟密度主线的房次曲线台" },
];

const STATE_TEXT = {
  open: "空档开放",
  promoted: "已原子升正",
  mean_attempt: "均值尝试已整笔撤销",
};

const TOKEN_TEXT = {
  free: "互斥牌空闲",
  held: "互斥牌占用中",
  done: "互斥牌已办结",
};

export const GapSidebar = {
  props: ["runCode", "token", "view"],
  emits: ["nav", "changed"],
  data() {
    return {
      pages: GAP_PAGES,
      board: null,
      loading: false,
      busyKey: "",
      notes: {},
      forms: {},
    };
  },
  mounted() {
    this.loadBoard();
  },
  watch: {
    runCode() {
      this.loadBoard();
    },
    token() {
      this.loadBoard();
    },
  },
  methods: {
    shortTime,
    stateText(state) {
      return STATE_TEXT[state] || state || "未知";
    },
    tokenText(token) {
      if (!token) return "本断点未挂互斥牌";
      const holder = token.holder_route ? ` · ${token.holder_route}${token.holder_request ? "/" + token.holder_request : ""}` : "";
      return `${token.token_code} · ${TOKEN_TEXT[token.state] || token.state}${holder}`;
    },
    latestDraft(gap) {
      const drafts = gap.drafts || [];
      return drafts.length ? drafts[drafts.length - 1] : null;
    },
    formOf(beatNo) {
      if (!this.forms[beatNo]) {
        this.forms[beatNo] = { density: "27.0", humidity: "52.0" };
      }
      return this.forms[beatNo];
    },
    setNote(beatNo, text, kind = "info") {
      this.notes = { ...this.notes, [beatNo]: { text, kind } };
    },
    async loadBoard() {
      if (!this.token || !this.runCode) {
        this.board = null;
        return;
      }
      this.loading = true;
      try {
        this.board = await request(
          `/api/smoke/curveshift/gap-fill/state?run_code=${encodeURIComponent(this.runCode)}`,
          { token: this.token },
        );
        (this.board.gaps || []).forEach((gap) => this.formOf(gap.beat_no));
      } catch (err) {
        this.board = null;
        this.setNote(0, err.message || "断点看板读不到", "error");
      } finally {
        this.loading = false;
      }
    },
    async runAction(key, beatNo, path, body) {
      this.busyKey = key;
      try {
        const data = await request(path, { method: "POST", body, token: this.token });
        this.setNote(beatNo, data.text || data.decision || "已处理", data.ok ? "ok" : "warn");
        await this.loadBoard();
        this.$emit("changed");
        return data;
      } catch (err) {
        this.setNote(beatNo, err.message || "操作失败", "error");
        return null;
      } finally {
        this.busyKey = "";
      }
    },
    jiaAttempt(gap) {
      return this.runAction(
        `jia-${gap.beat_no}`,
        gap.beat_no,
        "/api/smoke/curveshift/gap-fill/jia-mean-attempt",
        { run_code: this.runCode, beat_no: gap.beat_no, request_id: `ui-jia-${Date.now()}` },
      );
    },
    yiDraft(gap) {
      const form = this.formOf(gap.beat_no);
      const body = { run_code: this.runCode, beat_no: gap.beat_no, request_id: `ui-draft-${Date.now()}` };
      const density = Number(form.density);
      const humidity = Number(form.humidity);
      if (form.density !== "" && form.humidity !== "" && Number.isFinite(density) && Number.isFinite(humidity)) {
        body.density = density;
        body.humidity = humidity;
      }
      return this.runAction(`draft-${gap.beat_no}`, gap.beat_no, "/api/smoke/curveshift/gap-fill/yi-draft", body);
    },
    yiMeasure(gap) {
      const draft = this.latestDraft(gap);
      if (!draft) {
        this.setNote(gap.beat_no, "影子匣里还没有草案，先「草案入影子匣」", "warn");
        return null;
      }
      const form = this.formOf(gap.beat_no);
      const density = Number(form.density);
      const humidity = Number(form.humidity);
      if (!Number.isFinite(density) || !Number.isFinite(humidity)) {
        this.setNote(gap.beat_no, "先填齐补测烟密度与湿度", "error");
        return null;
      }
      return this.runAction(
        `measure-${gap.beat_no}`,
        gap.beat_no,
        "/api/smoke/curveshift/gap-fill/yi-measure",
        { draft_code: draft.draft_code, density, humidity },
      );
    },
    yiPromote(gap) {
      const draft = this.latestDraft(gap);
      const body = { request_id: `ui-promote-${Date.now()}` };
      if (draft) {
        body.draft_code = draft.draft_code;
      } else {
        body.run_code = this.runCode;
        body.beat_no = gap.beat_no;
      }
      return this.runAction(`promote-${gap.beat_no}`, gap.beat_no, "/api/smoke/curveshift/gap-fill/yi-promote", body);
    },
    goPage(page) {
      this.$emit("nav", page.id);
    },
  },
  template: `
    <aside class="gap-sidebar" aria-label="曲线断点侧栏">
      <div class="gap-side-head">
        <h3>断点侧栏</h3>
        <span class="gap-cut-no">smokedry-05 · 第5刀</span>
      </div>

      <nav class="gap-pages" aria-label="断点侧栏五页">
        <button
          v-for="page in pages"
          :key="page.id"
          type="button"
          class="gap-page-btn"
          :class="{ on: view === page.id }"
          @click="goPage(page)"
        >{{ page.label }}</button>
      </nav>

      <p class="gap-rule">
        口径：班末均值只算不写，甲路径强填即整笔撤销；补洞只走乙路径
        「影子匣草案 → 补测到手 → 原子升正」。同一空档一块互斥牌，两路不混用。
      </p>

      <div class="gap-board" v-if="board">
        <p class="gap-board-title">
          {{ board.run_code }} 的断点账
          <span class="num">正式点 {{ board.curve_book.official_point_count }}</span>
        </p>

        <article v-for="gap in board.gaps" :key="gap.beat_no" class="gap-card">
          <header class="gap-card-head">
            <strong>第{{ gap.beat_no }}拍 · {{ shortTime(gap.sampled_at) }}</strong>
            <span class="gap-badge" :class="'state-' + gap.state">{{ stateText(gap.state) }}</span>
          </header>
          <p class="gap-meta num">
            规范时刻 {{ gap.sampled_at }} · 节拍 {{ gap.cadence_minutes }} 分钟
          </p>
          <p class="gap-meta" v-if="gap.official_point">
            曲线册正式点：烟密度 {{ gap.official_point.density }} / 湿度 {{ gap.official_point.humidity }}
            （{{ gap.official_point.probe_id }} · id {{ gap.official_point.id }}）
          </p>
          <p class="gap-meta gap-token-line">{{ tokenText(gap.token) }}</p>

          <ul class="gap-draft-list" v-if="gap.drafts.length">
            <li v-for="draft in gap.drafts" :key="draft.draft_code" :class="{ promoted: draft.status === 'promoted' }">
              <span class="num">{{ draft.draft_code }}</span>
              <span>{{ draft.status === 'promoted' ? '已升正' : '影子匣草案' }}</span>
              <span class="num" v-if="draft.density !== null">{{ draft.density }} / {{ draft.humidity }}</span>
              <span class="gap-on-book" :class="{ yes: draft.on_official_curve }">
                {{ draft.on_official_curve ? '对账：已在正式曲线' : '对账：未进正式曲线' }}
              </span>
            </li>
          </ul>

          <div class="gap-form">
            <label>补测烟密度
              <input v-model="formOf(gap.beat_no).density" inputmode="decimal" placeholder="如 27.0" />
            </label>
            <label>补测湿度
              <input v-model="formOf(gap.beat_no).humidity" inputmode="decimal" placeholder="如 52.0" />
            </label>
          </div>

          <div class="gap-actions">
            <button type="button" class="gap-btn jia" :disabled="busyKey === 'jia-' + gap.beat_no" @click="jiaAttempt(gap)">
              甲 · 班末均值填平（禁用）
            </button>
            <button type="button" class="gap-btn yi" :disabled="busyKey === 'draft-' + gap.beat_no" @click="yiDraft(gap)">
              乙 · 草案入影子匣
            </button>
            <button type="button" class="gap-btn yi" :disabled="busyKey === 'measure-' + gap.beat_no" @click="yiMeasure(gap)">
              乙 · 补测登记
            </button>
            <button type="button" class="gap-btn promote" :disabled="busyKey === 'promote-' + gap.beat_no" @click="yiPromote(gap)">
              乙 · 原子升正
            </button>
          </div>

          <p v-if="notes[gap.beat_no]" class="gap-note" :class="'note-' + notes[gap.beat_no].kind">
            {{ notes[gap.beat_no].text }}
          </p>
        </article>

        <p v-if="!board.gaps.length" class="gap-empty">
          当前房次没有断点空桩。切到 <strong>R-2401</strong> 可看第九拍
          2026-04-11T07:40:00 的空桩、影子匣与互斥牌。
        </p>

        <p class="gap-shadow-count num">
          影子匣草案 {{ board.shadow_box.draft_count }} 份 · 已升正 {{ board.shadow_box.promoted_count }} 份
        </p>
      </div>
      <p v-else class="gap-loading">{{ loading ? "正在并读四本账…" : "登录后载入断点账" }}</p>
    </aside>
  `,
};
