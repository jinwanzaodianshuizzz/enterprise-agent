import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import { createApp } from 'vue'

import App from './App.vue'
import { restore } from './composables/useAuth'
import { router } from './router'
import './styles/main.css'

/**
 * 应用入口。
 *
 * **Element Plus 全量注册** —— 第一阶段组件不多，全量引入的体积代价
 * 可以接受；按需引入留给组件使用统计稳定之后。
 *
 * **先恢复认证态，再挂载路由** —— 路由守卫读的是恢复后的认证态；
 * 顺序反了的话，刷新页面会被守卫判成「未登录」而弹回登录页。
 */
restore()

createApp(App).use(ElementPlus).use(router).mount('#app')
