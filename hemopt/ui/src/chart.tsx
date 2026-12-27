// Tidsgrafer byggda på Grafanas uPlot-komponenter. En y-axel per graf.
import { dateTimeFormat, type GrafanaTheme2, systemDateFormats } from '@grafana/data';
import { AxisPlacement, GraphDrawStyle, LineInterpolation, ScaleDirection, ScaleOrientation, VisibilityMode } from '@grafana/schema';
import {
  LegendDisplayMode, PanelChrome, SeriesTable, TooltipPlugin2, UPlotChart, UPlotConfigBuilder, useTheme2, VizLegend,
} from '@grafana/ui';
import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import type { AlignedData } from 'uplot';
import type { Num } from './api';

// Svenska datum på axlarna.
systemDateFormats.update({
  fullDate: 'YYYY-MM-DD HH:mm:ss', useBrowserLocale: false,
  interval: { millisecond: 'HH:mm:ss.SSS', second: 'HH:mm:ss', minute: 'HH:mm', hour: 'D/M HH:mm', day: 'D/M', month: 'YYYY-MM', year: 'YYYY' },
});

/** Färgsynssäkra färger (kontrollerade mot panelens bakgrund i ljust och mörkt). */
export const palette = (t: GrafanaTheme2) =>
  t.isDark ? ['#338ced', '#e76624', '#00a888'] : ['#257de0', '#f47230', '#00b894'];

export function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setW(Math.floor(el.clientWidth)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

export function Panel(props: {
  title: string; description?: string; height: number; actions?: ReactNode;
  children: (w: number, h: number) => ReactNode;
}) {
  const [ref, width] = useWidth();
  return (
    <div ref={ref} style={{ height: props.height, minWidth: 0 }}>
      {width > 0 && (
        <PanelChrome title={props.title} description={props.description} actions={props.actions} width={width} height={props.height}>
          {(w, h) => <>{props.children(w, h)}</>}
        </PanelChrome>
      )}
    </div>
  );
}

export interface Line { label: string; values: Num[]; color: string; bars?: boolean; step?: boolean; fill?: boolean }

export function TimeChart(props: {
  width: number; height: number; ts: number[]; lines: Line[]; format: (v: number) => string;
  axis?: (v: number) => string; band?: { lo: number; hi: number }; zero?: boolean; daily?: boolean;
}) {
  const theme = useTheme2();
  const { ts, lines, band, zero, daily, format } = props;
  const legend = lines.length > 1;
  const h = props.height - (legend ? 28 : 0);
  const shape = lines.map((l) => `${l.label}${l.color}${l.bars}${l.step}${l.fill}`).join('|');
  const bars = lines.some((l) => l.bars);
  const latest = useRef(ts);
  latest.current = ts;
  const config = useMemo(() => {
    const b = new UPlotConfigBuilder('browser');
    b.addScale({ scaleKey: 'x', isTime: true, orientation: ScaleOrientation.Horizontal, direction: ScaleDirection.Right,
      range: () => {
        const t = latest.current, pad = bars ? (daily ? 432e5 : 18e5) : 0;
        return [t[0] * 1000 - pad, t[t.length - 1] * 1000 + pad];
      } });
    b.addAxis({ scaleKey: 'x', isTime: true, placement: AxisPlacement.Bottom, theme, timeZone: 'browser', grid: { show: false } });
    b.addScale({ scaleKey: 'y', orientation: ScaleOrientation.Vertical, direction: ScaleDirection.Up,
      softMin: zero ? 0 : band ? band.lo - 0.3 : undefined, softMax: zero ? 0 : band ? band.hi + 0.3 : undefined });
    b.addAxis({ scaleKey: 'y', placement: AxisPlacement.Left, theme, size: 64, formatValue: (v) => (props.axis ?? format)(v) });
    for (const l of lines) {
      b.addSeries({
        scaleKey: 'y', theme, lineColor: l.color, lineWidth: l.bars ? 0 : 2, fillColor: l.bars ? l.color : undefined,
        fillOpacity: l.bars ? 90 : l.fill ? 10 : 0, showPoints: VisibilityMode.Never, pointColor: l.color, pointSize: 8,
        drawStyle: l.bars ? GraphDrawStyle.Bars : GraphDrawStyle.Line, barWidthFactor: 0.75, barMaxWidth: 24, barAlignment: 0,
        lineInterpolation: l.step ? LineInterpolation.StepAfter : LineInterpolation.Linear, spanNulls: false,
      });
    }
    if (band) {
      b.addHook('drawClear', (u) => {
        const y1 = u.valToPos(band.hi, 'y', true), y2 = u.valToPos(band.lo, 'y', true);
        u.ctx.save();
        u.ctx.fillStyle = theme.colors.action.hover;
        u.ctx.fillRect(u.bbox.left, y1, u.bbox.width, y2 - y1);
        u.ctx.restore();
      });
    }
    b.setCursor({ points: { size: 8 }, drag: { x: false, y: false } });
    return b;
    // Data ändras utan att grafen byggs om; därför bara formen här.
  }, [theme, shape, band?.lo, band?.hi, zero, daily]);
  const data = useMemo(() => [ts.map((t) => t * 1000), ...lines.map((l) => l.values)] as AlignedData, [ts, lines]);
  if (!ts.length || !lines.some((l) => l.values.some((v) => v != null))) return <Empty />;
  return (
    <>
      <UPlotChart width={props.width} height={h} data={data} config={config}>
        <TooltipPlugin2 config={config} hoverMode={1} render={(_u, idxs) => {
          const i = idxs.find((x) => x != null);
          if (i == null) return null;
          const when = dateTimeFormat(ts[i] * 1000, { format: daily ? 'YYYY-MM-DD' : 'YYYY-MM-DD HH:mm' });
          return (
            <div style={{ padding: 8 }}>
              <SeriesTable timestamp={when} series={lines.map((l) => ({
                color: l.color, label: l.label, value: l.values[i] == null ? '–' : format(l.values[i]!),
              }))} />
            </div>
          );
        }} />
      </UPlotChart>
      {legend && (
        <VizLegend placement="bottom" displayMode={LegendDisplayMode.List} readonly
          items={lines.map((l) => ({ label: l.label, color: l.color, yAxis: 1 }))} />
      )}
    </>
  );
}

export const Empty = ({ text = 'Ingen data ännu.' }: { text?: string }) => {
  const t = useTheme2();
  return <div style={{ display: 'grid', placeItems: 'center', height: '100%', color: t.colors.text.secondary }}>{text}</div>;
};
