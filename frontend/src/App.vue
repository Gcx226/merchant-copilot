<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()

const menus = [
  { path: '/', label: '经营概览', icon: 'DataBoard' },
  { path: '/chat', label: '对话参谋', icon: 'ChatDotRound' },
  { path: '/approvals', label: '审批中心', icon: 'Checked' },
  { path: '/memories', label: '长期记忆', icon: 'Collection' },
]

const title = computed(() => route.meta.title || '经营概览')
const subtitle = computed(() => route.meta.subtitle || '')
</script>

<template>
  <el-container class="shell">
    <el-aside width="230px" class="sidebar">
      <div class="brand">
        <div class="brand-mark">M</div>
        <div>
          <div class="brand-name">merchant-copilot</div>
          <div class="brand-sub">ACME 商家参谋</div>
        </div>
      </div>
      <el-menu
        router
        :default-active="route.path"
        class="nav"
        background-color="transparent"
        text-color="#9fb3c8"
        active-text-color="#ffffff"
      >
        <el-menu-item v-for="item in menus" :key="item.path" :index="item.path">
          <el-icon><component :is="item.icon" /></el-icon>
          <span>{{ item.label }}</span>
        </el-menu-item>
      </el-menu>
      <div class="sidebar-foot">
        <div class="safe-note">
          模型只能暂存提案。<br />
          所有写操作在审批中心人工确认后才生效。
        </div>
      </div>
    </el-aside>

    <el-container>
      <el-header height="64px" class="topbar">
        <div>
          <div class="page-title">{{ title }}</div>
          <div class="page-sub">{{ subtitle }}</div>
        </div>
        <el-tag effect="plain" round type="info">演示数据 · ACME 商城</el-tag>
      </el-header>
      <el-main class="main">
        <router-view v-slot="{ Component }">
          <keep-alive>
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </el-main>
    </el-container>
  </el-container>
</template>
