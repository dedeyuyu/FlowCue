import React, { useState } from 'react';
import { Globe, Pin, Play, Plus, Trash2, Upload, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { BrowserOverview } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

export const AddBrowserModal: React.FC<{
  groups: string[];
  onClose: () => void;
  onUpdated: (ov: BrowserOverview) => void;
}> = ({ groups, onClose, onUpdated }) => {
  const { pushToast } = useAppStore();
  const [name, setName] = useState('');
  const [exePath, setExePath] = useState('');
  const [userDataDir, setUserDataDir] = useState('');
  const [profileDir, setProfileDir] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [group, setGroup] = useState(groups[0] || '默认分组');

  const handleAdd = async () => {
    if (!exePath.trim()) return pushToast('请选择或填写浏览器 exe 路径', 'warn');
    try {
      const r = await api.bmAddInstallation({
        name: name.trim(),
        exe_path: exePath.trim(),
        user_data_dir: userDataDir.trim(),
        profile_dir: profileDir.trim(),
        display_name: displayName.trim(),
        group,
      });
      onUpdated(r.overview);
      pushToast(`已添加/扫描 ${r.added} 个分身`, 'success');
      onClose();
    } catch (e: any) {
      pushToast(`添加失败: ${e.message}`, 'error');
    }
  };

  const handleImportLnk = async () => {
    const files = await window.flowcueNative?.pickFiles?.({
      title: '选择浏览器桌面快捷方式 (.lnk)',
      multi: true,
      filters: [{ name: 'Shortcuts', extensions: ['lnk'] }],
    });
    if (!files?.length) return;
    try {
      const r = await api.bmImportShortcuts(files, group);
      onUpdated(r.overview);
      pushToast(`导入 .lnk 完成：成功 ${r.imported} 个（跳过 ${r.skipped.length} 个）`, 'success');
      onClose();
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-700 w-full max-w-lg p-5 space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between font-bold text-sm">
          <span>➕ 添加浏览器分身 / 导入 .lnk</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>
        <div className="flex gap-2">
          <button onClick={handleImportLnk} className="flex-1 inline-flex items-center justify-center gap-1.5 py-2 rounded-lg bg-indigo-600 text-white font-semibold cursor-pointer">
            <Upload className="w-3.5 h-3.5" /> 一键导入桌面 .lnk 快捷方式
          </button>
        </div>
        <div className="grid grid-cols-2 gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="浏览器名称（如 Chrome）" className="px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
          <select value={group} onChange={(e) => setGroup(e.target.value)} className="px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800">
            {(groups.length ? groups : ['默认分组']).map((g) => <option key={g} value={g}>{g}</option>)}
          </select>
        </div>
        <div className="flex gap-1.5">
          <input value={exePath} onChange={(e) => setExePath(e.target.value)} placeholder="browser.exe 完整路径" className="flex-1 px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
          <button
            onClick={async () => {
              const f = await window.flowcueNative?.pickFiles?.({ title: '选择浏览器可执行文件', filters: [{ name: 'EXE', extensions: ['exe'] }] });
              if (f?.[0]) setExePath(f[0]);
            }}
            className="px-2.5 py-1 rounded border cursor-pointer"
          >选择</button>
        </div>
        <div className="flex gap-1.5">
          <input value={userDataDir} onChange={(e) => setUserDataDir(e.target.value)} placeholder="User Data 根目录（留空跳过自动扫描）" className="flex-1 px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
          <button
            onClick={async () => {
              const f = await window.flowcueNative?.pickFolder?.({ title: '选择 User Data 目录' });
              if (f?.[0]) setUserDataDir(f[0]);
            }}
            className="px-2.5 py-1 rounded border cursor-pointer"
          >目录</button>
        </div>
        <div className="grid grid-cols-2 gap-2">
          <input value={profileDir} onChange={(e) => setProfileDir(e.target.value)} placeholder="单分身目录名（可选，如 Profile 1）" className="px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
          <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="显示名称（可选）" className="px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
        </div>
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
          <button onClick={handleAdd} className="px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer">保存/扫描</button>
        </div>
      </div>
    </div>
  );
};

export const WebSettingsModal: React.FC<{
  selectedIds: string[];
  overview: BrowserOverview;
  onClose: () => void;
  onUpdated: (ov: BrowserOverview) => void;
}> = ({ selectedIds, overview, onClose, onUpdated }) => {
  const { pushToast } = useAppStore();
  const [flowUrl, setFlowUrl] = useState('');
  const [vidsUrl, setVidsUrl] = useState('');
  const [gptUrl, setGptUrl] = useState('');
  const [museUrl, setMuseUrl] = useState('');
  const [newName, setNewName] = useState('');
  const [newUrl, setNewUrl] = useState('');
  const [entries, setEntries] = useState(overview.custom_entries || []);

  const handleBatchSave = async () => {
    if (!selectedIds.length) return pushToast('请先勾选至少一个分身', 'warn');
    const urls: Record<string, string> = {};
    if (flowUrl.trim()) urls.flow_url = flowUrl.trim();
    if (vidsUrl.trim()) urls.vids_url = vidsUrl.trim();
    if (gptUrl.trim()) urls.gpt_url = gptUrl.trim();
    if (museUrl.trim()) urls.muse_url = museUrl.trim();
    const r = await api.bmBatchUrls(selectedIds, urls);
    onUpdated(r.overview);
    pushToast(`已批量更新 ${r.affected} 个分身的记忆页（Flow 自动补 ?hl=zh-CN）`, 'success');
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-700 w-full max-w-2xl p-5 space-y-4 text-xs" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between font-bold text-sm">
          <span className="flex items-center gap-1.5"><Globe className="w-4 h-4 text-blue-600" /> 网页设置 & 自定义网站预设库</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
          <div className="font-bold">批量修改选中 ({selectedIds.length}) 分身的记忆网址（留空不改）</div>
          <div className="grid grid-cols-2 gap-2">
            <input value={flowUrl} onChange={(e) => setFlowUrl(e.target.value)} placeholder="Flow 网址（自动补 ?hl=zh-CN）" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            <input value={vidsUrl} onChange={(e) => setVidsUrl(e.target.value)} placeholder="Vids 网址" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            <input value={gptUrl} onChange={(e) => setGptUrl(e.target.value)} placeholder="GPT 网址" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            <input value={museUrl} onChange={(e) => setMuseUrl(e.target.value)} placeholder="Muse 网址" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
          </div>
          <div className="flex items-center gap-2">
            <button onClick={handleBatchSave} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer">批量写入网址</button>
            <button
              onClick={async () => {
                const r = await api.bmRememberOnline();
                onUpdated(r.overview);
                pushToast(`📌 已记住 ${r.updated} 个在线窗口当前页面`, 'success');
              }}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer"
            >
              <Pin className="w-3.5 h-3.5" /> 记住全部在线页
            </button>
          </div>
        </div>

        <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
          <div className="font-bold">自定义常用网站预设库</div>
          <div className="flex gap-1.5">
            <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="网站名" className="w-32 px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800" />
            <input value={newUrl} onChange={(e) => setNewUrl(e.target.value)} placeholder="https://..." className="flex-1 px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800" />
            <button
              onClick={async () => {
                if (!newName.trim() || !newUrl.trim()) return;
                const r = await api.bmAddCustomEntry(newName.trim(), newUrl.trim());
                setEntries(r.entries || []);
                setNewName('');
                setNewUrl('');
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 text-white cursor-pointer"
            >
              <Plus className="w-3 h-3" /> 添加
            </button>
          </div>
          <div className="space-y-1 max-h-36 overflow-y-auto">
            {entries.map((en: any) => (
              <div key={en.id} className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-slate-50 dark:bg-slate-950">
                <span className="font-semibold">{en.name}</span>
                <span className="text-slate-400 truncate flex-1">{en.url}</span>
                <button
                  disabled={!selectedIds.length}
                  onClick={() => api.bmLaunch(selectedIds, 'custom', en.url).then(() => pushToast(`已用 ${en.name} 打开选中浏览器`, 'success'))}
                  className="px-2 py-0.5 rounded bg-blue-600 text-white disabled:opacity-40 cursor-pointer"
                >打开</button>
                <button
                  onClick={async () => {
                    const r = await api.bmDeleteCustomEntry(en.id);
                    setEntries(r.entries || []);
                  }}
                  className="text-rose-500 p-0.5 cursor-pointer"
                ><Trash2 className="w-3.5 h-3.5" /></button>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};

export const LaunchVidsBatchModal: React.FC<{
  groups: string[];
  onClose: () => void;
}> = ({ groups, onClose }) => {
  const { pushToast } = useAppStore();
  const [group, setGroup] = useState(groups[0] || '');
  const [count, setCount] = useState(5);
  const [skipExhausted, setSkipExhausted] = useState(true);

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white dark:bg-slate-900 rounded-2xl border p-5 w-96 space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between font-bold text-sm">
          <span>🎬 批量打开 Vids 分身</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>
        <label className="block space-y-1">
          <span className="text-slate-500">目标分组</span>
          <select value={group} onChange={(e) => setGroup(e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800">
            <option value="">全部分组</option>
            {groups.map((g) => <option key={g} value={g}>{g}</option>)}
          </select>
        </label>
        <label className="block space-y-1">
          <span className="text-slate-500">打开数量上限</span>
          <input type="number" min={1} max={30} value={count} onChange={(e) => setCount(Number(e.target.value) || 5)} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
        </label>
        <label className="inline-flex items-center gap-1.5 cursor-pointer">
          <input type="checkbox" checked={skipExhausted} onChange={(e) => setSkipExhausted(e.target.checked)} className="accent-orange-600" />
          自动跳过本月额度已满的 Vids 号
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <button onClick={onClose} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
          <button
            onClick={async () => {
              const r = await api.bmLaunchVidsBatch({ group, count, skip_exhausted: skipExhausted });
              if (!r.ok) pushToast(r.error || '打开失败', 'warn');
              else pushToast(`已批量打开 ${r.launched} 个 Vids 分身`, 'success');
              onClose();
            }}
            className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-orange-600 text-white font-semibold cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" /> 立即打开
          </button>
        </div>
      </div>
    </div>
  );
};
