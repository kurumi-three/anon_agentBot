import { SpaceIcon } from '../components/SpaceNav';

export function SettingsOverlay({ settingsUrl, settingsLoading, closeSettings }: {
  settingsUrl: string; settingsLoading: boolean; closeSettings: () => void;
}) {
  return <>
      {settingsUrl && <div className="space-settings-overlay" role="dialog" aria-label="设置">
        <button className="space-settings-close" type="button" onClick={closeSettings} aria-label="返回桌宠空间" title="返回桌宠空间">
          <SpaceIcon name="arrow" size={18} />
        </button>
        <iframe className="space-settings-frame" src={settingsUrl} title="PersonAI 设置" referrerPolicy="no-referrer" />
      </div>}
      {settingsLoading && <div className="space-settings-loading" role="status">正在打开设置… <button type="button" onClick={closeSettings}>取消</button></div>}
  </>;
}
