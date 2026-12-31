import React from 'react';
import { X } from 'lucide-react';
import { useAppStore } from '../store/useAppStore';

export const ToastHost: React.FC = () => {
  const { toasts, dismissToast } = useAppStore();
  if (!toasts.length) return null;

  return (
    <div className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-md pointer-events-none">
      {toasts.map((t) => {
        const tone =
          t.level === 'success'
            ? 'bg-emerald-600 text-white'
            : t.level === 'error'
            ? 'bg-rose-600 text-white'
            : t.level === 'warn'
            ? 'bg-amber-600 text-white'
            : 'bg-slate-900 text-white dark:bg-slate-800 border border-slate-700';
        return (
          <div
            key={t.id}
            className={`pointer-events-auto flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl shadow-lg text-xs font-medium ${tone}`}
          >
            <span className="leading-snug">{t.message}</span>
            <button onClick={() => dismissToast(t.id)} className="opacity-75 hover:opacity-100 cursor-pointer shrink-0">
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
};
