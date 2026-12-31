import React, { useState } from 'react';
import { FileText, Save, Upload, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface StoryOutlineModalProps {
  projectDir: string;
  projectName: string;
  initialOutline: string;
  storyRootDir: string;
  onClose: () => void;
  onSaved: () => void;
}

export const StoryOutlineModal: React.FC<StoryOutlineModalProps> = ({
  projectDir,
  projectName,
  initialOutline,
  storyRootDir,
  onClose,
  onSaved,
}) => {
  const { pushToast } = useAppStore();
  const [tab, setTab] = useState<'edit' | 'import'>(projectDir ? 'edit' : 'import');
  const [outline, setOutline] = useState(initialOutline || '');
  const [rawTsv, setRawTsv] = useState('');
  const [rootDir, setRootDir] = useState(storyRootDir || '');
  const [saving, setSaving] = useState(false);

  const handleSaveOutline = async () => {
    if (!projectDir) return pushToast('当前未选中故事项目', 'warn');
    setSaving(true);
    try {
      await api.storySaveOutline(projectDir, outline);
      pushToast('已保存当前项目大纲', 'success');
      onSaved();
      onClose();
    } catch (e: any) {
      pushToast(`保存大纲失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleImportTsv = async () => {
    if (!rawTsv.trim()) return pushToast('请先粘贴 TSV 大纲内容', 'warn');
    setSaving(true);
    try {
      const r = await api.storyImportOutlines(rawTsv, rootDir.trim());
      pushToast(`📥 成功导入并创建 ${r.created_count} 个故事项目`, 'success');
      setRawTsv('');
      onSaved();
      onClose();
    } catch (e: any) {
      pushToast(`批量导入失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-3xl max-h-[86vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FileText className="w-4 h-4 text-indigo-600" />
            <span className="text-sm font-bold">故事大纲与批量建项目</span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-5 pt-2 border-b border-slate-200 dark:border-slate-800 flex gap-2">
          <button
            onClick={() => setTab('edit')}
            disabled={!projectDir}
            className={`px-3 py-2 font-semibold border-b-2 cursor-pointer disabled:opacity-40 ${
              tab === 'edit' ? 'border-indigo-600 text-indigo-600' : 'border-transparent text-slate-500'
            }`}
          >
            📝 编辑当前项目大纲 {projectName ? `· ${projectName}` : ''}
          </button>
          <button
            onClick={() => setTab('import')}
            className={`px-3 py-2 font-semibold border-b-2 cursor-pointer ${
              tab === 'import' ? 'border-indigo-600 text-indigo-600' : 'border-transparent text-slate-500'
            }`}
          >
            📥 批量 TSV 导入大纲建项目
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-3">
          {tab === 'edit' ? (
            <>
              <div className="text-slate-500">
                编辑并保存至项目目录大纲文件（同步兼容经典版 FlowCue 故事大纲格式）。
              </div>
              <textarea
                rows={14}
                value={outline}
                onChange={(e) => setOutline(e.target.value)}
                placeholder="在此输入或修改当前故事项目的核心大纲、反转爽点、角色设定与情绪节奏..."
                className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono leading-relaxed focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </>
          ) : (
            <>
              <div className="space-y-1">
                <label className="font-semibold text-slate-600 dark:text-slate-300">目标故事根目录（留空使用当前配置）</label>
                <input
                  value={rootDir}
                  onChange={(e) => setRootDir(e.target.value)}
                  placeholder="D:\故事视频根目录"
                  className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </div>
              <div className="text-slate-500">
                从 Google 表格 / Excel 复制多行粘贴（Tab 分隔：项目名 &lt;TAB&gt; 故事大纲），系统将自动创建对应故事目录并写入大纲。
              </div>
              <textarea
                rows={12}
                value={rawTsv}
                onChange={(e) => setRawTsv(e.target.value)}
                placeholder={"01_善良老人逆袭\t老奶奶卖菜被恶霸欺负，神秘青年暗中相助并打脸恶霸...\n02_雨夜善举\t外表凶狠的货车司机救助雨夜孕妇..."}
                className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono leading-relaxed focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </>
          )}
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            取消
          </button>
          {tab === 'edit' ? (
            <button
              onClick={handleSaveOutline}
              disabled={saving || !projectDir}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer disabled:opacity-50"
            >
              <Save className="w-3.5 h-3.5" /> {saving ? '保存中...' : '保存大纲'}
            </button>
          ) : (
            <button
              onClick={handleImportTsv}
              disabled={saving}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer disabled:opacity-50"
            >
              <Upload className="w-3.5 h-3.5" /> {saving ? '导入中...' : '批量创建项目'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
