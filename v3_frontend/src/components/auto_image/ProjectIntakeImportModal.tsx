import React, { useEffect, useState } from 'react';
import { BookOpen, FileSpreadsheet, Music, Save, Trash2, Upload, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';
import { AtlasRecipePickerModal } from '../atlas/AtlasRecipePickerModal';

const COL_ROLES = [
  { id: 'task_code', label: '任务编号' },
  { id: 'manager', label: '管理员' },
  { id: 'ref_url', label: '参考链接' },
  { id: 'chinese_script', label: '中文文案' },
  { id: 'foreign_script', label: '外语文案' },
  { id: 'boss_note', label: '老板备注' },
  { id: 'keyframe_ref_url', label: '关键帧链接' },
  { id: 'empty', label: '忽略此列' },
];

const DEFAULT_MAPPING = ['task_code', 'manager', 'ref_url', 'chinese_script', 'foreign_script', 'boss_note', 'keyframe_ref_url'];

interface ProjectIntakeImportModalProps {
  projectName: string;
  initialTab?: 'import' | 'edit';
  onClose: () => void;
  onChanged: () => void;
}

export const ProjectIntakeImportModal: React.FC<ProjectIntakeImportModalProps> = ({
  projectName,
  initialTab = 'import',
  onClose,
  onChanged,
}) => {
  const { pushToast } = useAppStore();
  const [tab, setTab] = useState<'import' | 'edit'>(projectName && initialTab === 'edit' ? 'edit' : 'import');

  // Import state
  const [rawText, setRawText] = useState('');
  const [rawHtml, setRawHtml] = useState('');
  const [colMapping, setColMapping] = useState<string[]>([...DEFAULT_MAPPING]);
  const [previewRows, setPreviewRows] = useState<any[]>([]);
  const [skipExisting, setSkipExisting] = useState(true);
  const [importing, setImporting] = useState(false);

  // Edit current intake state
  const [intake, setIntake] = useState<Record<string, any>>({});
  const [songAsset, setSongAsset] = useState<Record<string, any>>({});
  const [saving, setSaving] = useState(false);
  const [showAtlasPicker, setShowAtlasPicker] = useState(false);

  useEffect(() => {
    if (!projectName) return;
    api
      .aiGetProjectIntake(projectName)
      .then((r) => {
        setIntake(r.intake || {});
        setSongAsset(r.song_asset || {});
      })
      .catch(() => {});
  }, [projectName]);

  const handlePreview = async (htmlOverride?: string, textOverride?: string, mappingOverride?: string[]) => {
    try {
      const r = await api.aiIntakePreview({
        html: htmlOverride ?? rawHtml,
        text: textOverride ?? rawText,
        column_mapping: mappingOverride ?? colMapping,
      });
      setPreviewRows(r.rows || []);
    } catch (e: any) {
      pushToast(`解析预览失败: ${e.message}`, 'error');
    }
  };

  const handleImport = async () => {
    if (!previewRows.length) return pushToast('请先粘贴表格并解析预览', 'warn');
    setImporting(true);
    try {
      const r = await api.aiIntakeImport({ rows: previewRows, skip_existing: skipExisting });
      pushToast(
        `✅ 成功建档 ${r.created_count} 个大任务${r.skipped?.length ? `（跳过重复 ${r.skipped.length} 条）` : ''}`,
        'success',
      );
      onChanged();
      onClose();
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    } finally {
      setImporting(false);
    }
  };

  const handleSaveIntake = async () => {
    if (!projectName) return;
    setSaving(true);
    try {
      const r = await api.aiSaveProjectIntake(projectName, intake);
      setIntake(r.intake);
      pushToast('💾 已保存项目档案并自动重算 oral_segments', 'success');
      onChanged();
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleAttachSong = async () => {
    if (!projectName) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '选择主唱歌曲音频（MP3/WAV/M4A）',
      filters: [{ name: 'Audio', extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] }],
    });
    if (!files?.[0]) return;
    try {
      const r = await api.aiAttachSongAsset(projectName, { audio_path: files[0] });
      setSongAsset(r.song_asset || {});
      pushToast(`🎤 已挂载歌曲资产: ${r.song_asset?.title || ''}`, 'success');
      onChanged();
    } catch (e: any) {
      pushToast(`挂载歌曲失败: ${e.message}`, 'error');
    }
  };

  const handleClearSong = async () => {
    if (!projectName) return;
    await api.aiClearSongAsset(projectName);
    setSongAsset({});
    pushToast('已清除歌曲资产', 'info');
    onChanged();
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-5xl h-[86vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="w-4 h-4 text-violet-600" />
            <span className="text-sm font-bold">7 列自定义建档导入 & 项目档案 (project_intake.json)</span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-5 pt-2 border-b border-slate-200 dark:border-slate-800 flex gap-2">
          <button onClick={() => setTab('import')} className={`px-3 py-2 font-semibold border-b-2 cursor-pointer ${tab === 'import' ? 'border-violet-600 text-violet-600' : 'border-transparent text-slate-500'}`}>
            📥 7列表格建档导入
          </button>
          <button onClick={() => setTab('edit')} disabled={!projectName} className={`px-3 py-2 font-semibold border-b-2 cursor-pointer disabled:opacity-40 ${tab === 'edit' ? 'border-violet-600 text-violet-600' : 'border-transparent text-slate-500'}`}>
            📝 编辑档案 {projectName ? `· ${projectName}` : ''}
          </button>
        </div>

        {tab === 'import' ? (
          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            <div className="grid grid-cols-7 gap-1.5">
              {colMapping.map((role, idx) => (
                <div key={idx} className="space-y-0.5">
                  <div className="text-[10px] text-slate-400">第 {idx + 1} 列</div>
                  <select
                    value={role}
                    onChange={(e) => {
                      const next = [...colMapping];
                      next[idx] = e.target.value;
                      setColMapping(next);
                      if (rawHtml || rawText) handlePreview(rawHtml, rawText, next);
                    }}
                    className="w-full px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px]"
                  >
                    {COL_ROLES.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
                  </select>
                </div>
              ))}
            </div>

            <textarea
              rows={5}
              value={rawText}
              onPaste={(e) => {
                const html = e.clipboardData.getData('text/html');
                const txt = e.clipboardData.getData('text/plain');
                if (html && html.includes('<tr')) {
                  setRawHtml(html);
                  setTimeout(() => handlePreview(html, txt), 0);
                } else {
                  setRawHtml('');
                  setTimeout(() => handlePreview('', txt), 0);
                }
              }}
              onChange={(e) => setRawText(e.target.value)}
              placeholder="直接从 Google 表格 / Excel 复制粘贴（自动保留 <a href> 完整超链接，兼容 4 列或 7 列）..."
              className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono"
            />

            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <button onClick={() => handlePreview()} className="px-3 py-1.5 rounded-lg bg-slate-800 text-white font-semibold cursor-pointer">
                  解析预览
                </button>
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input type="checkbox" checked={skipExisting} onChange={(e) => setSkipExisting(e.target.checked)} className="accent-violet-600" />
                  自动按任务编号/参考链接去重
                </label>
                {rawHtml && <span className="text-emerald-600 text-[11px]">✓ 已捕获 HTML 真实超链接</span>}
              </div>
              <button onClick={handleImport} disabled={importing || previewRows.length === 0} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold cursor-pointer disabled:opacity-50">
                <Upload className="w-3.5 h-3.5" /> {importing ? '导入中...' : `批量建档 (${previewRows.length})`}
              </button>
            </div>

            {previewRows.length > 0 && (
              <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-auto max-h-60">
                <table className="w-full text-[11px]">
                  <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
                    <tr>
                      <th className="p-1.5 text-left">编号</th>
                      <th className="p-1.5 text-left">管理员</th>
                      <th className="p-1.5 text-left">参考链接</th>
                      <th className="p-1.5 text-left">中文文案</th>
                      <th className="p-1.5 text-left">外语文案</th>
                      <th className="p-1.5 text-left">老板备注</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                    {previewRows.map((r, i) => (
                      <tr key={i}>
                        <td className="p-1.5 font-mono">{r.task_code}</td>
                        <td className="p-1.5">{r.manager}</td>
                        <td className="p-1.5 truncate max-w-[160px]" title={r.ref_url}>{r.ref_url}</td>
                        <td className="p-1.5 truncate max-w-[160px]">{r.chinese_script}</td>
                        <td className="p-1.5 truncate max-w-[160px]">{r.foreign_script}</td>
                        <td className="p-1.5 truncate max-w-[160px]">{r.boss_note}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            <div className="grid grid-cols-3 gap-2.5">
              <div>
                <label className="text-slate-500 block mb-0.5">任务编号</label>
                <input value={intake.task_code || ''} onChange={(e) => setIntake({ ...intake, task_code: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
              </div>
              <div>
                <label className="text-slate-500 block mb-0.5">管理员</label>
                <input value={intake.manager || ''} onChange={(e) => setIntake({ ...intake, manager: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
              </div>
              <div>
                <label className="text-slate-500 block mb-0.5">参考视频链接</label>
                <input value={intake.ref_url || ''} onChange={(e) => setIntake({ ...intake, ref_url: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="text-slate-500 block mb-0.5">中文文案</label>
                <textarea rows={4} value={intake.chinese_script || ''} onChange={(e) => setIntake({ ...intake, chinese_script: e.target.value })} className="w-full p-2 rounded-lg border bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-700" />
              </div>
              <div>
                <label className="text-slate-500 block mb-0.5">外语文案（保存自动生成 oral_segments: {(intake.oral_segments || []).length} 段）</label>
                <textarea rows={4} value={intake.foreign_script || ''} onChange={(e) => setIntake({ ...intake, foreign_script: e.target.value })} className="w-full p-2 rounded-lg border bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-700" />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="text-slate-500 block mb-0.5">老板备注</label>
                <textarea rows={2} value={intake.boss_note || ''} onChange={(e) => setIntake({ ...intake, boss_note: e.target.value })} className="w-full p-2 rounded-lg border bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-700" />
              </div>
              <div>
                <label className="text-slate-500 block mb-0.5">关键帧参考链接</label>
                <textarea rows={2} value={intake.keyframe_ref_url || ''} onChange={(e) => setIntake({ ...intake, keyframe_ref_url: e.target.value })} className="w-full p-2 rounded-lg border bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-700" />
              </div>
            </div>

            {/* Atlas Recipe & Song Asset */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              <div className="p-3 rounded-xl border border-amber-200 dark:border-amber-900 bg-amber-50/40 dark:bg-amber-950/20 flex items-center justify-between">
                <div>
                  <div className="font-bold flex items-center gap-1"><BookOpen className="w-3.5 h-3.5 text-amber-600" /> 创作图鉴配方</div>
                  <div className="text-[11px] text-slate-500">已挂载 {(intake.atlas_recipe || []).length} 张卡片</div>
                </div>
                <button onClick={() => setShowAtlasPicker(true)} className="px-2.5 py-1 rounded-lg bg-amber-500 text-white font-semibold cursor-pointer">
                  选择图鉴配方
                </button>
              </div>
              <div className="p-3 rounded-xl border border-pink-200 dark:border-pink-900 bg-pink-50/40 dark:bg-pink-950/20 flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-bold flex items-center gap-1"><Music className="w-3.5 h-3.5 text-pink-600" /> 唱歌剧情主唱音频</div>
                  <div className="text-[11px] text-slate-500 truncate">{songAsset?.path ? `${songAsset.title} (${songAsset.duration_s || 0}s)` : '未挂载'}</div>
                </div>
                <div className="flex gap-1 shrink-0">
                  <button onClick={handleAttachSong} className="px-2.5 py-1 rounded-lg bg-pink-600 text-white font-semibold cursor-pointer">导入</button>
                  {songAsset?.path && (
                    <button onClick={handleClearSong} className="p-1 rounded-lg border border-rose-300 text-rose-600 cursor-pointer"><Trash2 className="w-3.5 h-3.5" /></button>
                  )}
                </div>
              </div>
            </div>

            <div className="flex justify-end">
              <button onClick={handleSaveIntake} disabled={saving} className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer">
                <Save className="w-3.5 h-3.5" /> {saving ? '保存中...' : '保存项目档案'}
              </button>
            </div>
          </div>
        )}
      </div>

      {showAtlasPicker && (
        <AtlasRecipePickerModal
          initialSelected={intake.atlas_recipe || []}
          onClose={() => setShowAtlasPicker(false)}
          onConfirm={(ids) => {
            setIntake((prev) => ({ ...prev, atlas_recipe: ids }));
            setShowAtlasPicker(false);
          }}
        />
      )}
    </div>
  );
};
