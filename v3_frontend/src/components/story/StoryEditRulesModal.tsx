import React, { useState } from 'react';
import { FolderOpen, RotateCcw, Save, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface StoryEditRulesModalProps {
  initialRules: Record<string, any>;
  onClose: () => void;
  onSaved: (rules: Record<string, any>) => void;
}

export const StoryEditRulesModal: React.FC<StoryEditRulesModalProps> = ({ initialRules, onClose, onSaved }) => {
  const { pushToast } = useAppStore();
  const [rules, setRules] = useState<Record<string, any>>({
    watermark_enabled: false,
    watermark_path: '',
    auto_lufs_enabled: true,
    color_enhance_enabled: true,
    color_saturation: 1.12,
    color_contrast: 1.04,
    hw_accel_enabled: true,
    general_instructions: '',
    ...initialRules,
  });
  const [saving, setSaving] = useState(false);

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📋 全局剪辑通用要求（AI 极速剪辑自动合并）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
            <label className="inline-flex items-center gap-2 font-bold cursor-pointer">
              <input type="checkbox" checked={Boolean(rules.watermark_enabled)} onChange={(e) => setRules({ ...rules, watermark_enabled: e.target.checked })} className="accent-blue-600" />
              🖼️ 启用固定透明水印 PNG（顶层叠加）
            </label>
            <div className="flex gap-1.5">
              <input
                type="text"
                value={rules.watermark_path || ''}
                onChange={(e) => setRules({ ...rules, watermark_path: e.target.value })}
                placeholder="透明背景 PNG 水印路径..."
                className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              />
              <button
                onClick={async () => {
                  const fs = await window.flowcueNative?.pickFiles?.({ title: '选择水印 PNG', filters: [{ name: 'PNG', extensions: ['png', 'webp'] }] });
                  if (fs?.[0]) setRules({ ...rules, watermark_path: fs[0], watermark_enabled: true });
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 text-white cursor-pointer"
              >
                <FolderOpen className="w-3.5 h-3.5" /> 选择
              </button>
              <button onClick={() => setRules({ ...rules, watermark_path: '', watermark_enabled: false })} className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                清空
              </button>
            </div>
          </div>

          <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2.5">
            <div className="font-bold">⚡ 引擎默认开关</div>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={Boolean(rules.auto_lufs_enabled)} onChange={(e) => setRules({ ...rules, auto_lufs_enabled: e.target.checked })} className="accent-emerald-600" />
              🔊 自动响度均衡（Auto-LUFS + alimiter=0.95 防破音）
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input type="checkbox" checked={Boolean(rules.color_enhance_enabled)} onChange={(e) => setRules({ ...rules, color_enhance_enabled: e.target.checked })} className="accent-indigo-600" />
                🎨 画面色彩增强
              </label>
              <label className="inline-flex items-center gap-1">
                饱和度:
                <input type="number" step={0.02} min={0.5} max={2} value={rules.color_saturation ?? 1.12} onChange={(e) => setRules({ ...rules, color_saturation: Number(e.target.value) })} className="w-16 px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
              </label>
              <label className="inline-flex items-center gap-1">
                对比度:
                <input type="number" step={0.02} min={0.5} max={2} value={rules.color_contrast ?? 1.04} onChange={(e) => setRules({ ...rules, color_contrast: Number(e.target.value) })} className="w-16 px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
              </label>
            </div>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={Boolean(rules.hw_accel_enabled)} onChange={(e) => setRules({ ...rules, hw_accel_enabled: e.target.checked })} className="accent-blue-600" />
              🚀 优先硬件加速编码（NVENC / QSV / AMF 自动降级 libx264）
            </label>
          </div>

          <div className="space-y-1.5">
            <div className="font-bold">📝 通用剪辑要求（每行一条，AI 剪辑时自动合并执行）</div>
            <textarea
              rows={7}
              value={rules.general_instructions || ''}
              onChange={(e) => setRules({ ...rules, general_instructions: e.target.value })}
              className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono outline-none focus:border-blue-500"
            />
          </div>
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-between">
          <button
            onClick={() => setRules({ watermark_enabled: false, watermark_path: '', auto_lufs_enabled: true, color_enhance_enabled: true, color_saturation: 1.12, color_contrast: 1.04, hw_accel_enabled: true, general_instructions: '' })}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
          >
            <RotateCcw className="w-3.5 h-3.5" /> 恢复默认
          </button>
          <div className="flex gap-2">
            <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
            <button
              disabled={saving}
              onClick={async () => {
                setSaving(true);
                try {
                  const r = await api.storySaveEditRules(rules);
                  pushToast('💾 已保存全局剪辑通用要求', 'success');
                  onSaved(r.global_edit_rules);
                  onClose();
                } catch (e: any) {
                  pushToast(`保存失败: ${e.message}`, 'error');
                } finally {
                  setSaving(false);
                }
              }}
              className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-semibold cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" /> 保存规则
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
