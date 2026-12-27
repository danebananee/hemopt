import { css } from '@emotion/css';
import type { GrafanaTheme2 } from '@grafana/data';
import { BigValue, BigValueColorMode, BigValueGraphMode, BigValueTextMode, useStyles2, useTheme2 } from '@grafana/ui';
import type { ReactNode } from 'react';
import { useWidth } from './chart';

export const styles = (t: GrafanaTheme2) => ({
  page: css({ maxWidth: 1280, margin: '0 auto', padding: t.spacing(2), display: 'grid', gap: t.spacing(2),
    [t.breakpoints.down('sm')]: { padding: t.spacing(1), gap: t.spacing(1) } }),
  tabs: css({ background: t.colors.background.primary, borderBottom: `1px solid ${t.colors.border.weak}`,
    '& > div': { maxWidth: 1280, margin: '0 auto' } }),
  stats: css({ display: 'grid', gap: t.spacing(1), gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }),
  two: css({ display: 'grid', gap: t.spacing(2), gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
    [t.breakpoints.down('md')]: { gridTemplateColumns: 'minmax(0, 1fr)' } }),
  three: css({ display: 'grid', gap: t.spacing(1), gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
    [t.breakpoints.down('md')]: { gridTemplateColumns: 'minmax(0, 1fr)' } }),
  box: css({ background: t.colors.background.primary, border: `1px solid ${t.colors.border.weak}`,
    borderRadius: t.shape.radius.default, padding: t.spacing(2), minWidth: 0 }),
  h: css({ ...t.typography.h5, margin: t.spacing(0, 0, 1) }),
  muted: css({ color: t.colors.text.secondary, margin: 0 }),
  small: css({ color: t.colors.text.secondary, ...t.typography.bodySmall }),
  level: css({ textAlign: 'left', cursor: 'pointer', display: 'grid', gap: t.spacing(1), alignContent: 'start', font: 'inherit',
    color: t.colors.text.primary, background: t.colors.background.primary, border: `1px solid ${t.colors.border.weak}`,
    borderRadius: t.shape.radius.default, padding: t.spacing(2),
    '&:hover:not(:disabled)': { background: t.colors.emphasize(t.colors.background.primary, 0.03) },
    '&:focus-visible': { outline: `2px solid ${t.colors.primary.main}`, outlineOffset: 2 },
    '&[aria-pressed="true"]': { borderColor: t.colors.primary.border, boxShadow: `inset 0 0 0 1px ${t.colors.primary.border}` },
    '&:disabled': { opacity: 0.6, cursor: 'not-allowed' } }),
  row: css({ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: t.spacing(1), flexWrap: 'wrap' }),
  figure: css({ ...t.typography.h3, margin: 0, fontVariantNumeric: 'tabular-nums' }),
  table: css({ width: '100%', borderCollapse: 'collapse', fontVariantNumeric: 'tabular-nums',
    'th, td': { padding: t.spacing(0.75, 1), borderBottom: `1px solid ${t.colors.border.weak}`, textAlign: 'right' },
    'th:first-of-type, td:first-of-type': { textAlign: 'left', paddingLeft: 0 },
    th: { color: t.colors.text.secondary, fontWeight: t.typography.fontWeightMedium },
    'tr:last-child td': { borderBottom: 0 } }),
  scroll: css({ overflowX: 'auto' }),
  list: css({ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: t.spacing(1) }),
  form: css({ display: 'grid', gap: t.spacing(2), maxWidth: 720 }),
});

export const useUi = () => useStyles2(styles);

export function Box({ title, children }: { title?: string; children: ReactNode }) {
  const s = useUi();
  return <section className={s.box}>{title && <h2 className={s.h}>{title}</h2>}{children}</section>;
}

export function Stat(props: { title: string; value: string; tone?: 'good' | 'bad' }) {
  const theme = useTheme2();
  const s = useUi();
  const [ref, width] = useWidth();
  const color = props.tone === 'good' ? theme.colors.success.text : props.tone === 'bad' ? theme.colors.error.text : theme.colors.text.primary;
  return (
    <div ref={ref} className={s.box} style={{ padding: 0, height: 88 }}>
      {width > 0 && (
        <BigValue theme={theme} width={width} height={86} value={{ text: props.value, numeric: NaN, title: props.title, color }}
          colorMode={BigValueColorMode.Value} graphMode={BigValueGraphMode.None} textMode={BigValueTextMode.ValueAndName}
          text={{ titleSize: 13, valueSize: 26 }} />
      )}
    </div>
  );
}
