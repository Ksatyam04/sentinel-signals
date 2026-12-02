import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import { useId } from 'react';
import type { ReactNode } from 'react';
import { useSearchParams } from 'react-router-dom';

export interface Column<T> {
  heading: string;
  cell: (record: T) => ReactNode;
}

interface TableProps<T extends { id: string }> {
  title: string;
  records: readonly T[];
  columns: readonly Column<T>[];
  searchText: (record: T) => string;
  status?: { options: Record<string, string>; value: (record: T) => string };
}

const pageSize = 25;

export function RecordTable<T extends { id: string }>({
  title, records, columns, searchText, status,
}: TableProps<T>) {
  const headingId = useId();
  const statusId = useId();
  const [params, setParams] = useSearchParams();
  const query = params.get('q') ?? '';
  const requestedStatus = params.get('status') ?? '';
  const selectedStatus = status && Object.hasOwn(status.options, requestedStatus) ? requestedStatus : '';
  const requestedPage = Number(params.get('page') ?? '1');
  const normalizedQuery = query.trim().toLowerCase();
  const matches = records.filter(record => (
    (!selectedStatus || status?.value(record) === selectedStatus)
    && searchText(record).toLowerCase().includes(normalizedQuery)
  ));
  const pages = Math.max(1, Math.ceil(matches.length / pageSize));
  const page = Number.isSafeInteger(requestedPage) ? Math.max(1, Math.min(requestedPage, pages)) : 1;
  const offset = (page - 1) * pageSize;
  const visible = matches.slice(offset, offset + pageSize);

  function setFilter(key: 'q' | 'status', value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    next.delete('page');
    setParams(next, { replace: key === 'q' });
  }

  function setPage(value: number) {
    const next = new URLSearchParams(params);
    if (value === 1) next.delete('page');
    else next.set('page', String(value));
    setParams(next);
  }

  return (
    <section className="panel records" aria-labelledby={headingId}>
      <div className="records-header">
        <h2 id={headingId}>{title}</h2>
        <div className="filters">
          <label>
            <span>Search records</span>
            <span className="search-field">
              <Search size={16} aria-hidden="true" />
              <input type="search" value={query} maxLength={120} onChange={event => setFilter('q', event.target.value)} />
            </span>
          </label>
          {status && <div className="field">
            <label htmlFor={statusId}>Status</label>
            <select id={statusId} value={selectedStatus} onChange={event => setFilter('status', event.target.value)}>
              <option value="">All statuses</option>
              {Object.entries(status.options).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
            </select>
          </div>}
        </div>
      </div>
      {visible.length > 0 && <table aria-labelledby={headingId} className="record-table" role="table">
        <thead role="rowgroup"><tr role="row">
          {columns.map(column => <th key={column.heading} scope="col" role="columnheader">{column.heading}</th>)}
        </tr></thead>
        <tbody role="rowgroup">
          {visible.map(record => <tr key={record.id} role="row">
            {columns.map(column => <td key={column.heading} role="cell">
              <span className="cell-label" aria-hidden="true">{column.heading}</span>
              {column.cell(record)}
            </td>)}
          </tr>)}
        </tbody>
      </table>}
      <div className="records-footer">
        <p role="status">{visible.length
          ? `Showing ${offset + 1}–${offset + visible.length} of ${matches.length}`
          : 'No records match these filters.'}</p>
        {pages > 1 && <nav className="pager" aria-label={`${title} pagination`}>
          <button type="button" aria-label="Previous page" disabled={page === 1} onClick={() => setPage(page - 1)}>
            <ChevronLeft size={18} aria-hidden="true" />
          </button>
          <span>Page {page} of {pages}</span>
          <button type="button" aria-label="Next page" disabled={page === pages} onClick={() => setPage(page + 1)}>
            <ChevronRight size={18} aria-hidden="true" />
          </button>
        </nav>}
      </div>
    </section>
  );
}
