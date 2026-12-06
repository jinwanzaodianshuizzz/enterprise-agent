import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import { createApp } from 'vue'

import App from './App.vue'
import './styles/main.css'

/**
 * 应用入口。
 *
 * **Element Plus 全量注册** —— 第一阶段组件不多，全量引入的体积代价
 * 可以接受；按需引入留给 Phase 1.3 之后（有真实的组件使用统计再做）。
 */
createApp(App).use(ElementPlus).mount('#app')
