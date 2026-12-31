import React, { useState } from 'react';
import { X } from 'lucide-react';
import { api } from '../../lib/api';
import type { ProjectSummaryRow } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface RenameProjectModalProps {
  project: ProjectSummaryRow;
  onClose: () => void;
  onRenamed: (oldPath: string, newPath: string) => void;
}

export const RenameProjectModal: React.FC<RenameProjectModalProps> = ({ project, onClose, onRenamed }) => {
  const { pushToast } = useAppStore();
  const [index, setIndex] = useState<number>(project.index || 1);
  const [col1Name, setCol1Name] = useState<string>(project.col1_name || '');
  const [col7Notes, setCol7Notes] = useState<string>(project.col7_notes || '');
  const [saving, setSaving] = useState(false);

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-md p-5 space-y-3 shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between text-sm font-bold">
          <span>✏️ 重命名项目（同步磁盘文件夹与 project_id）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>
        <label className="block space-y-1">
          <span className="text-slate-500">项目序号</span>
          <input
            type="number"
            min={1}
            value={index}
            onChange={(e) => setIndex(Math.max(1, Number(e.target.value)))}
            className="w-24 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-slate-500">项目名称 (col1_name)</span>
          <input
            type="text"
            value={col1Name}
            onChange={(e) => setCol1Name(e.target.value)}
            className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
          />
        </label>
        <label className="block space-y-1">
          <span className="text-slate-500">备注后缀 (col7_notes，可选)</span>
          <input
            type="text"
            value={col7Notes}
            onChange={(e) => setCol7Notes(e.target.value)}
            className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
          />
        </label>
        <div className="flex justify-end gap-2 pt-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            取消
          </button>
          <button
            disabled={saving || !col1Name.trim()}
            onClick={async () => {
              setSaving(true);
              try {
                const r = await api.projRename({
                  path: project.path,
                  index,
                  col1_name: col1Name.trim(),
                  col7_notes: col7Notes.trim(),
                });
                pushToast(`✅ 已重命名为 ${r.project_id}`, 'success');
                onRenamed(r.old_path, r.new_path);
                onClose();
              } catch (e: any) {
                pushToast(`重命名失败: ${e.message}`, 'error');
              } finally {
                setSaving(false);
              }
            }}
            className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
          >
            确认重命名
          </button>
        </div>
      </div>
    </div>
  );
};
