/**
 * The parts of the page that need three.js, loaded when they are first shown (#195). The
 * start screen, the catalog and the lists of parts come without it.
 */
import { lazy, Suspense, type ComponentProps } from "react";
import { LoadingModel, ViewerFrame } from "./ViewerFrame";

const LazyModelView = lazy(() =>
  import("./ModelView").then((module) => ({ default: module.ModelView })),
);
const LazyDesigner = lazy(() =>
  import("./Designer").then((module) => ({ default: module.Designer })),
);
const LazyWorkcell = lazy(() =>
  import("./Workcell").then((module) => ({ default: module.Workcell })),
);
const LazyTrackView = lazy(() =>
  import("./TrackView").then((module) => ({ default: module.TrackView })),
);
const LazyCustomPartForm = lazy(() =>
  import("./CustomPartForm").then((module) => ({ default: module.CustomPartForm })),
);

export function ModelView(props: ComponentProps<typeof LazyModelView>) {
  return (
    <Suspense fallback={<ViewerFrame stage={<LoadingModel />} />}>
      <LazyModelView {...props} />
    </Suspense>
  );
}

export function CustomPartForm(props: ComponentProps<typeof LazyCustomPartForm>) {
  return (
    <Suspense fallback={<LoadingModel />}>
      <LazyCustomPartForm {...props} />
    </Suspense>
  );
}

/** The Robot Designer (#301), with three.js, only once it is opened. */
export function Designer(props: ComponentProps<typeof LazyDesigner>) {
  return (
    <Suspense fallback={<LoadingModel />}>
      <LazyDesigner {...props} />
    </Suspense>
  );
}

/** The workcell designer (#328), with three.js, only once it is opened. */
export function Workcell() {
  return (
    <Suspense fallback={<LoadingModel />}>
      <LazyWorkcell />
    </Suspense>
  );
}

/** A recorded TCP path against the model (#330), with three.js, only once it is opened. */
export function TrackView() {
  return (
    <Suspense fallback={<LoadingModel />}>
      <LazyTrackView />
    </Suspense>
  );
}
