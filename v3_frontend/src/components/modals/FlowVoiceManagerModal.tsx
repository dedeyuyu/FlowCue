import React, { useEffect, useState } from 'react';
import { Mic, Plus, Trash2, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface VoiceItem {
  name: string;
  style?: string;
  desc?: string;
  is_custom?: boolean;
}

export const FlowVoiceManagerModal: React.FC<{
  onClose: () => void;
  onSelect?: (name: string, style: string) => void;
}> = ({ onClose, onSelect }) => {
  const { pushToast } = useAppStore();
  const [voices, setVoices] = useState<VoiceItem[]>([]);
  const [name, setName] = useState('');
  const [style, setStyle] = useState('');
  const [desc, setDesc] = useState('');

  const load = async () => {
    try {
      const res = await api.voicesList();
      setVoices(res.voices || []);
    } catch (e: any) {
      pushToast(`加载语音库失败: ${e.message}`, 'error');
    }
  };

  useEffect(() => {
    load();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const handleAdd = async (alsoSelect = false) => {
    if (!name.trim()) return pushToast('请输入角色语音名称', 'warn');
    try {
      const res = await api.voicesAdd(name.trim(), style.trim(), desc.trim());
      setVoices(res.voices || []);
      if (alsoSelect && onSelect) {
        onSelect(name.trim(), style.trim());
        onClose();
        return;
      }
      setName('');
      setStyle('');
      setDesc('');
      pushToast('已添加到自定义语音库', 'success');
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const handleDelete = async (voiceName: string) => {
    try {
      const res = await api.voicesDelete(voiceName);
      setVoices(res.voices || []);
      pushToast(`已删除语音「${voiceName}」`, 'info');
    } catch (e: any) {
      pushToast(`删除失败: ${e.message}`, 'error');
    }
  };

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg max-h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="font-bold text-sm flex items-center gap-1.5">
            <Mic className="w-4 h-4 text-violet-500" /> Google Flow 角色语音管理
          </div>
          <button onClick={onClose} className="p-1 rounded hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="p-4 border-b border-slate-200 dark:border-slate-800 space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') handleAdd(Boolean(onSelect)); }}
              placeholder="语音名称（如 Orus / Mateo）"
              className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
            />
            <input
              value={style}
              onChange={(e) => setStyle(e.target.value)}
              placeholder="默认演绎风格（可选）"
              className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
            />
          </div>
          <div className="flex gap-2">
            <input value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="备注说明（可选）" className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
            <button onClick={() => handleAdd(false)} className="px-3 py-1.5 rounded-lg bg-slate-900 dark:bg-blue-600 text-white font-semibold flex items-center gap-1 cursor-pointer">
              <Plus className="w-3.5 h-3.5" /> 添加
            </button>
            {onSelect && (
              <button onClick={() => handleAdd(true)} className="px-3 py-1.5 rounded-lg bg-violet-600 text-white font-semibold cursor-pointer">
                保存并选用
              </button>
            )}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
          {voices.map((v) => (
            <div
              key={v.name}
              onDoubleClick={() => { if (onSelect) { onSelect(v.name, v.style || ''); onClose(); } }}
              className="px-4 py-2 flex items-center justify-between gap-2 hover:bg-slate-50 dark:hover:bg-slate-800/50 cursor-pointer"
            >
              <div className="min-w-0 flex-1">
                <div className="font-semibold flex items-center gap-1.5">
                  <span>{v.name}</span>
                  {v.is_custom && <span className="text-[10px] px-1.5 py-0.5 rounded bg-violet-50 text-violet-600 dark:bg-violet-950 dark:text-violet-300">自定义</span>}
                </div>
                {(v.style || v.desc) && <div className="text-[11px] text-slate-400 truncate">{[v.style, v.desc].filter(Boolean).join(' · ')}</div>}
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {onSelect && (
                  <button
                    onClick={() => { onSelect(v.name, v.style || ''); onClose(); }}
                    className="px-2 py-1 rounded bg-blue-50 text-blue-600 dark:bg-blue-950 dark:text-blue-300 hover:bg-blue-100 cursor-pointer"
                  >
                    选用
                  </button>
                )}
                {v.is_custom && (
                  <button onClick={() => handleDelete(v.name)} className="p-1 rounded text-rose-500 hover:bg-rose-50 cursor-pointer">
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
