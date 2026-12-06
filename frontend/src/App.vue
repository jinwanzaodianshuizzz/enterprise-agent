<script setup lang="ts">
/**
 * 应用外壳 —— 只承载路由出口。
 *
 * **页面逻辑不进外壳** —— 登录页与聊天页各自持有自己的状态。
 */
</script>

<template>
  <router-view />
</template>
