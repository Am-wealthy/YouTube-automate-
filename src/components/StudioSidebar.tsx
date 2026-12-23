import { Film, FileText, Workflow, BookOpen, Smartphone, X } from 'lucide-react';

export type StudioTab = 'remote' | 'overview' | 'scripts' | 'pipeline' | 'architecture';

interface StudioSidebarProps {
  activeTab: StudioTab;
  onSelectTab: (tab: StudioTab) => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  scriptsCount: number;
  autoScheduleEnabled: boolean;
  videosPerDay: number;
  privacyStatus?: string;
}

const NAV_ITEMS: Array<{ id: StudioTab; label: string; icon: typeof Film }> = [
  { id: 'remote', label: 'Remote Control', icon: Smartphone },
  { id: 'overview', label: 'Studio Overview', icon: Film },
  { id: 'scripts', label: 'Script & Storyboard', icon: FileText },
  { id: 'pipeline', label: 'Render & Cloud', icon: Workflow },
  { id: 'architecture', label: 'Architecture', icon: BookOpen },
];

export function StudioSidebar({
  activeTab,
  onSelectTab,
  mobileOpen,
  onCloseMobile,
  scriptsCount,
  autoScheduleEnabled,
  videosPerDay,
  privacyStatus = 'private',
}: StudioSidebarProps) {
  const sidebarBody = (
    <div className="flex h-full flex-col bg-white border-r border-slate-200">
      <div className="flex h-16 items-center justify-between px-6 border-b border-slate-200 shrink-0">
        <a
          href="#overview"
          onClick={(e) => {
            e.preventDefault();
            onSelectTab('overview');
            onCloseMobile();
          }}
          className="font-display text-[17px] font-bold tracking-tight text-slate-900 whitespace-nowrap shrink-0"
        >
          DocuStream Studio
        </a>
        <button
          type="button"
          onClick={onCloseMobile}
          aria-label="Close navigation menu"
          className="lg:hidden rounded-md p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-900"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      <nav aria-label="Studio navigation" className="flex-1 px-3 py-5 space-y-1">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const isActive = activeTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                onSelectTab(item.id);
                onCloseMobile();
              }}
              aria-current={isActive ? 'page' : undefined}
              className={`w-full flex items-center justify-between gap-3 rounded-md px-3 py-2.5 text-sm font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#B91C1C] ${
                isActive
                  ? 'bg-slate-100 text-slate-900'
                  : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <Icon
                  className={`h-4 w-4 shrink-0 ${isActive ? 'text-[#B91C1C]' : 'text-slate-400'}`}
                  aria-hidden="true"
                />
                <span>{item.label}</span>
              </span>
              {item.id === 'scripts' && (
                <span className="font-mono text-xs text-slate-500 tabular-nums">{scriptsCount}</span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="border-t border-slate-200 px-5 py-4 text-xs text-slate-500 space-y-1.5">
        <div className="font-medium text-slate-700">Pipeline Defaults</div>
        <div className="flex items-center justify-between gap-2">
          <span>Model</span>
          <span className="font-mono text-slate-700 truncate">3.5-flash-lite</span>
        </div>
        <div className="flex items-center justify-between gap-2">
          <span>Schedule</span>
          <span className="text-slate-700 tabular-nums">
            {autoScheduleEnabled ? `${videosPerDay}/day active` : 'Paused'}
          </span>
        </div>
        <div className="flex items-center justify-between gap-2">
          <span>Upload privacy</span>
          <span className="font-mono text-slate-700">{privacyStatus}</span>
        </div>
      </div>
    </div>
  );

  return (
    <>
      <aside className="hidden lg:block lg:w-[252px] lg:shrink-0 lg:sticky lg:top-0 lg:h-screen">
        {sidebarBody}
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button
            type="button"
            aria-label="Dismiss navigation backdrop"
            onClick={onCloseMobile}
            className="fixed inset-0 bg-slate-900/40"
          />
          <div className="relative z-10 w-[272px] max-w-[85vw] h-full shadow-xl">{sidebarBody}</div>
        </div>
      )}
    </>
  );
}
