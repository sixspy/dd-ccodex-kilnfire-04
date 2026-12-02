import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;
export function createCartLoad() {
  return defineComponent({
    name: "CartLoad",
    setup() {
      const items = ref([]);
      const form = ref({ code: "", shelf_tiers: 6 });
      const msg = ref("");
      async function load() { items.value = (await api("/api/carts")).items || []; }
      async function create() {
        msg.value = "";
        try { await api("/api/carts", { method: "POST", body: form.value }); await load(); }
        catch (e) { msg.value = e.message; }
      }
      async function occupy(id) {
        try { await api(`/api/carts/${id}/occupy`, { method: "POST", body: {} }); await load(); }
        catch (e) { msg.value = e.message; }
      }
      async function release(id) {
        try { await api(`/api/carts/${id}/release`, { method: "POST", body: {} }); await load(); }
        catch (e) { msg.value = e.message; }
      }
      onMounted(load);
      return { items, form, msg, create, occupy, release, load };
    },
    template: `
    <div class="panel">
      <h3>窑车装窑</h3>
      <p class="muted">齐装口径：装窑边（匣钵层位明细）覆盖 1..层数 全部层位才算齐套；「状态=loaded」仅为装窑占用角标，不得冒充齐装完成。</p>
      <div class="row">
        <div><label>车号</label><input v-model="form.code" /></div>
        <div><label>层数</label><input type="number" v-model.number="form.shelf_tiers" /></div>
        <div><label>&nbsp;</label><button class="primary" @click="create">登记窑车</button></div>
      </div>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
    </div>
    <div class="panel">
      <table>
        <thead><tr><th>ID</th><th>车号(位号)</th><th>层数</th><th>装窑齐套对读</th><th>装窑边</th><th>车档角标</th><th></th></tr></thead>
        <tbody>
          <tr v-for="it in items" :key="it.id">
            <td>{{ it.id }}</td><td>{{ it.code }}</td><td>{{ it.shelf_tiers }}</td>
            <td>
              <span :class="it.ready ? 'tag-ok' : 'tag-bad'">
                {{ it.ready ? '齐套 ' + (it.covered_tiers || []).length + '/' + it.required_tiers + ' 层' : '未齐套' }}
              </span>
              <div class="muted" v-if="!it.ready && it.missing_tiers && it.missing_tiers.length">
                缺层位 {{ it.missing_tiers.join(',') }}
              </div>
            </td>
            <td class="muted">{{ it.line_count || 0 }} 笔 / {{ it.piece_count || 0 }} 件</td>
            <td>{{ it.status }}</td>
            <td>
              <button class="ghost" @click="occupy(it.id)">装窑占用</button>
              <button class="ghost" @click="release(it.id)">释放</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
