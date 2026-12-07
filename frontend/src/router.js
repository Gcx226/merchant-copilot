import { createRouter, createWebHashHistory } from 'vue-router'

import Approvals from './views/Approvals.vue'
import Chat from './views/Chat.vue'
import Overview from './views/Overview.vue'

// hash 路由：FastAPI 的 StaticFiles 只兜住 `/`，hash 方式不需要服务端做 SPA 回退
const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {
      path: '/',
      name: 'overview',
      component: Overview,
      meta: { title: '经营概览', subtitle: '店铺 KPI、销量趋势与库存风险一屏掌握' },
    },
    {
      path: '/chat',
      name: 'chat',
      component: Chat,
      meta: { title: '对话参谋', subtitle: '自然语言查数据、拟方案；任何写操作都要人工审批' },
    },
    {
      path: '/approvals',
      name: 'approvals',
      component: Approvals,
      meta: { title: '审批中心', subtitle: '待审批提案在此决策，护栏按审批时刻的数据重新校验' },
    },
  ],
})

router.afterEach((to) => {
  document.title = (to.meta.title ? `${to.meta.title} · ` : '') + 'merchant-copilot'
})

export default router
