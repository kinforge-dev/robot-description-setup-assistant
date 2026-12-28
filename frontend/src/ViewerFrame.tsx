import type { ReactNode } from "react";

/** The 3D view with a panel next to it. Also used while there is no model to show. */
export function ViewerFrame({
  stage,
  panel,
}: {
  stage: ReactNode;
  panel?: ReactNode;
}) {
  return (
    <div className="viewer3d">
      <div className="viewer-stage">{stage}</div>
      {panel && <div className="viewer-panel">{panel}</div>}
    </div>
  );
}

export function LoadingModel() {
  return (
    <div className="viewer-loading-overlay" role="status">
      <span className="viewer-spinner" />
      Loading model…
    </div>
  );
}
