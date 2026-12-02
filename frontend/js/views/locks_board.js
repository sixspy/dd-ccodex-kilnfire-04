import { api } from "../api.js";
const { ref, onMounted, onUnmounted, defineComponent } = Vue;

const F04_KEY = "齐装起烧互斥";

export function createLocksBoard() {
  return defineComponent({
    name: "LocksBoard",
    setup() {
      const holders = ref([]);
      const traces = ref([]);
      const mutexTraces = ref([]);
      const msg = ref("");
      const timer = ref(null);
      async function load() {
        try {
          const data = await api("/api/locks");
          holders.value = data.holders || [];
          traces.value = data.traces || [];
          mutexTraces.value = data.mutex_traces || [];
          msg.value = "";
        } catch (e) { msg.value = e.message; }
      }
      function keyTraces() {
        // 优先用后端专账（该键近 200 笔完整胜负痕）；旧接口回退到最近 50 条过滤
        if (mutexTraces.value && mutexTraces.value.length) return mutexTraces.value;
        return (traces.value || []).filter((t) => t.lock_key === F04_KEY);
      }
      onMounted(() => {
        load();
        timer.value = setInterval(load, 3000);
      });
      onUnmounted(() => { if (timer.value) clearInterval(timer.value); });
      return { holders, traces, msg, load, keyTraces, F04_KEY };
    },
    template: `
    <div class="panel">
      <h3>争用锁页 · 窑次写口互斥</h3>
      <p class="muted">占位键 <code>{{ F04_KEY }}</code> 钉死 kilnfire-04 齐装起烧互斥：并发起烧只许一路持锁落正式戳；败方会话只留 lost 争用痕，正式窑次位禁写。本页每 3 秒刷新，也可手动刷新。</p>
      <button class="ghost" @click="load">刷新争用锁</button>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
    </div>
    <div class="panel">
      <h3>齐装起烧互斥 · 最近争用痕</h3>
      <table>
        <thead><tr><th>时间</th><th>占位键</th><th>会话</th><th>结果</th></tr></thead>
        <tbody>
          <tr v-for="t in keyTraces()" :key="'k' + t.id">
            <td>{{ t.created_at }}</td><td>{{ t.lock_key }}</td>
            <td>{{ t.actor }}</td>
            <td><span :class="t.result === 'won' ? 'tag-ok' : 'tag-bad'">{{ t.result === 'won' ? '持锁成功' : '争用失败(lost)' }}</span></td>
          </tr>
          <tr v-if="!keyTraces().length"><td colspan="4" class="muted">暂无「齐装起烧互斥」争用痕（运行 race_kf_f04_cart 并发压迫后此处可见逐路痕迹）</td></tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>当前持锁占位</h3>
      <table>
        <thead><tr><th>占位键</th><th>持锁会话</th><th>代次</th><th>过期时间</th></tr></thead>
        <tbody>
          <tr v-for="h in holders" :key="h.lock_key">
            <td>{{ h.lock_key }}</td><td>{{ h.holder }}</td><td>{{ h.generation }}</td><td class="muted">{{ h.expires_at }}</td>
          </tr>
          <tr v-if="!holders.length"><td colspan="4" class="muted">无残留占位（起烧事务结束即释放）</td></tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>全部争用痕（最近 50 条）</h3>
      <table>
        <thead><tr><th>ID</th><th>时间</th><th>锁键</th><th>会话</th><th>结果</th></tr></thead>
        <tbody>
          <tr v-for="t in traces" :key="t.id">
            <td>{{ t.id }}</td><td>{{ t.created_at }}</td><td>{{ t.lock_key }}</td><td>{{ t.actor }}</td>
            <td><span :class="t.result === 'won' ? 'tag-ok' : 'tag-bad'">{{ t.result }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
