import React from 'react';
import { ExternalLink, Layers, Sparkles } from 'lucide-react';
import { api } from '../lib/api';
import { useAppStore } from '../store/useAppStore';

interface MigrationPlaceholderProps {
  title: string;
  phase: string;
  description: string;
}

export const MigrationPlaceholderPage: React.FC<MigrationPlaceholderProps> = ({ title, phase, description }) => {
  const { pushToast, setActiveTab } = useAppStore();

  const handleOpenLegacy = async () => {
    try {
      const res = await api.launchLegacyApp();
      if (res.ok) {
        pushToast('已打开经典版 FlowCue (v2.1.47)，双版本共享全部项目与配置数据', 'info');
      } else {
        pushToast(res.error || '无法启动经典版', 'error');
      }
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    }
  };

  return (
    <div className="h-full flex items-center justify-center bg-slate-50 dark:bg-slate-950 p-8">
      <div className="max-w-lg w-full rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-8 text-center space-y-5 shadow-sm">
        <div className="w-12 h-12 mx-auto rounded-2xl bg-blue-50 dark:bg-blue-950 text-blue-600 dark:text-blue-400 flex items-center justify-center">
          <Layers className="w-6 h-6" />
        </div>
        <div className="space-y-1.5">
          <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950 text-indigo-700 dark:text-indigo-300 text-xs font-semibold">
            <Sparkles className="w-3.5 h-3.5" />
            v3.0 零停机迁移计划 · {phase}
          </div>
          <h2 className="text-xl font-bold text-slate-900 dark:text-white">{title}</h2>
          <p className="text-sm text-slate-500 dark:text-slate-400 leading-relaxed">{description}</p>
        </div>

        <div className="rounded-xl bg-slate-50 dark:bg-slate-800/60 p-3.5 text-xs text-slate-600 dark:text-slate-300 text-left space-y-1">
          <div>• 当前 <strong>v3.0 第一阶段</strong> 已 100% 完成最重、最易卡顿的「👁️ 快速审核」与「🎨 全自动生图 + 🖼️ 看图与返修」原生重构。</div>
          <div>• 现有经典版 <strong>FlowCue v2.1.47</strong> 完整保留且与 v3.0 共享同一数据目录，随时可无缝并行使用。</div>
        </div>

        <div className="flex items-center justify-center gap-3 pt-1">
          <button
            onClick={() => setActiveTab('quick_review')}
            className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-semibold cursor-pointer"
          >
            返回 60fps 快速审核
          </button>
          <button
            onClick={handleOpenLegacy}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-sm font-medium text-slate-700 dark:text-slate-200 cursor-pointer"
          >
            <ExternalLink className="w-4 h-4" />
            打开经典版使用此模块
          </button>
        </div>
      </div>
    </div>
  );
};
