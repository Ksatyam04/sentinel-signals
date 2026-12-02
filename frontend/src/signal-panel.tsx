import { useId, useState } from 'react';
import type { CycleSignals, SignalSeries } from './workflow';

const samplesPerPage = 25;
const axisNumbers = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 5 });

function SignalPlot({ series, duration }: { series: SignalSeries; duration: number }) {
  const { points, unit, sensor_id, sample_rate_hz, downsampled_for_display } = series;
  const samplePeriod = 1 / sample_rate_hz;
  const [observedMin, observedMax] = points.reduce(
    ([low, high], point) => [Math.min(low, point.value), Math.max(high, point.value)],
    [Infinity, -Infinity],
  );
  const padding = observedMin === observedMax ? (Math.abs(observedMin) || 1) * 0.05 : 0;
  const low = observedMin - padding;
  const high = observedMax + padding;
  const x = (seconds: number) => seconds / duration * 640;
  const y = (value: number) => (high - value) / (high - low) * 180 + 8;
  const nextSampleGap = samplePeriod * 1.001;
  const path = downsampled_for_display ? undefined : points.map(({ t_seconds, value }, index) => {
    const startsSegment = index === 0 || t_seconds - points[index - 1].t_seconds > nextSampleGap;
    return `${startsSegment ? 'M' : 'L'}${x(t_seconds)},${y(value)}`;
  }).join(' ');

  return (
    <div className="signal-chart" role="img" aria-label={`${sensor_id} signal in ${unit} over ${duration} seconds within the cycle`}>
      <div className="axis-values" aria-hidden="true">
        {[high, (high + low) / 2, low].map((value, index) => <span key={index}>{axisNumbers.format(value)}</span>)}
      </div>
      <div className="chart-content" aria-hidden="true">
        <svg viewBox="0 0 640 196" preserveAspectRatio="none" focusable="false">
          {[8, 98, 188].map(tick => <line key={tick} className="gridline" x1="0" x2="640" y1={tick} y2={tick} />)}
          {path && <path data-signal-line="" className="trace" d={path} />}
          {points.map(({ t_seconds, value }, index) => {
            const isIsolated = (index === 0 || t_seconds - points[index - 1].t_seconds > nextSampleGap)
              && (index === points.length - 1 || points[index + 1].t_seconds - t_seconds > nextSampleGap);
            if (!downsampled_for_display && !isIsolated && points.length > 50) return null;
            return <circle className="sample-dot" key={t_seconds} cx={x(t_seconds)} cy={y(value)} r="3">
              <title>{t_seconds} s · {value} {unit}</title>
            </circle>;
          })}
        </svg>
        <div className="axis-ticks">
          {[0, duration / 4, duration / 2, duration * 3 / 4, duration].map((value, index) => (
            <span key={index}>{axisNumbers.format(value)}</span>
          ))}
        </div>
        <div className="axis-title">Seconds within cycle</div>
      </div>
    </div>
  );
}

function SignalValues({ series }: { series: SignalSeries }) {
  const [page, setPage] = useState(0);
  const { points, unit, sensor_id } = series;
  const pages = Math.max(1, Math.ceil(points.length / samplesPerPage));
  const currentPage = Math.min(page, pages - 1);
  const start = currentPage * samplesPerPage;
  return (
    <details className="signal-values">
      <summary>Sample values</summary>
      <table className="values-table">
        <caption>{sensor_id} displayed samples</caption>
        <thead><tr><th scope="col">Time (s)</th><th scope="col">Value ({unit})</th></tr></thead>
        <tbody>
          {points.slice(start, start + samplesPerPage).map(point => (
            <tr key={point.t_seconds}><td>{point.t_seconds}</td><td>{point.value}</td></tr>
          ))}
        </tbody>
      </table>
      {pages > 1 && <nav className="pager" aria-label="Sample values pagination">
        <button type="button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>Previous samples</button>
        <span role="status">Page {currentPage + 1} of {pages}</span>
        <button type="button" disabled={currentPage === pages - 1} onClick={() => setPage(currentPage + 1)}>Next samples</button>
      </nav>}
    </details>
  );
}

export function SignalPanel({ cycle }: { cycle: CycleSignals }) {
  const [selected, setSelected] = useState('');
  const headingId = useId();
  const channelId = useId();
  const series = cycle.series.find(channel => channel.sensor_id === selected) ?? cycle.series[0];
  return (
    <section className="panel signal-panel" aria-labelledby={headingId}>
      <div className="signal-header">
        <div>
          <h2 id={headingId}>Cycle signals</h2>
          <p>Cycle <code>{cycle.cycle_id}</code></p>
        </div>
        {series && <div className="field">
          <label htmlFor={channelId}>Channel</label>
          <select id={channelId} value={series.sensor_id} onChange={event => setSelected(event.target.value)}>
            {cycle.series.map(channel => <option key={channel.sensor_id}>{channel.sensor_id}</option>)}
          </select>
        </div>}
      </div>
      {series ? <div className="signal-body">
        <h3>{series.sensor_id} <span className="muted">({series.unit})</span></h3>
        <p className="signal-metadata">
          <span>{series.sample_rate_hz} Hz native rate</span>
          <span>{series.sample_count.toLocaleString('en-US')} native samples</span>
          {series.downsampled_for_display && <span className="badge info">Display downsample</span>}
        </p>
        {series.points.length > 0 ? <>
          {series.downsampled_for_display && <p className="muted">{series.display_method} · {series.points.length} displayed samples</p>}
          <SignalPlot series={series} duration={cycle.durationSeconds} />
          <SignalValues key={`${cycle.cycle_id}/${series.sensor_id}`} series={series} />
        </> : <p>No samples available for this channel.</p>}
      </div> : <p className="signal-body">No channels available for this cycle.</p>}
    </section>
  );
}
