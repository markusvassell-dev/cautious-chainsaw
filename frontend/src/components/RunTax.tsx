/**
 * The T2 panel: GIFI, Schedule 8, Schedule 1 and the two year-end watches.
 *
 * The design rule this component exists to hold up: **a proposed figure and a confirmed
 * one never look the same.** An unconfirmed Schedule 1 line is visibly unconfirmed, the
 * total says it is provisional, and the confirm button is the only thing that changes
 * either. If that distinction ever blurs, the system has started filing positions nobody
 * chose, which is the one thing it must not do.
 */

import AccountBalanceIcon from '@mui/icons-material/AccountBalance';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ReceiptLongIcon from '@mui/icons-material/ReceiptLong';
import WarningAmberIcon from '@mui/icons-material/WarningAmber';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  formatMoney,
  type BookkeepingRun,
  type GifiTrialBalance,
  type WorkingTrialBalance,
  type HstReconciliation,
  type ScheduleEight,
  type ScheduleOne,
  type ShareholderLoanWatch,
} from '../api/client';

export default function RunTax({
  run,
  canManage,
}: {
  run: BookkeepingRun;
  canManage: boolean;
}) {
  const [gifi, setGifi] = useState<GifiTrialBalance | null>(null);
  const [schedule1, setSchedule1] = useState<ScheduleOne | null>(null);
  const [schedule8, setSchedule8] = useState<ScheduleEight | null>(null);
  const [loan, setLoan] = useState<ShareholderLoanWatch | null>(null);
  const [hst, setHst] = useState<HstReconciliation | null>(null);
  const [working, setWorking] = useState<WorkingTrialBalance | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [g, s1, s8, l, h, wtb] = await Promise.all([
        api.get<GifiTrialBalance>(`/api/runs/${run.id}/gifi-trial-balance`),
        api.get<ScheduleOne>(`/api/runs/${run.id}/schedule-1`),
        api.get<ScheduleEight>(
          `/api/clients/${encodeURIComponent(run.client_ref)}/cca`,
        ),
        api.get<ShareholderLoanWatch>(`/api/runs/${run.id}/shareholder-loan`),
        api.get<HstReconciliation>(`/api/runs/${run.id}/hst`),
        api.get<WorkingTrialBalance>(`/api/runs/${run.id}/working-trial-balance`),
      ]);
      setGifi(g);
      setSchedule1(s1);
      setSchedule8(s8);
      setLoan(l);
      setHst(h);
      setWorking(wtb);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the T2 panel');
    }
  }, [run.id, run.client_ref]);

  useEffect(() => {
    void load();
  }, [load]);

  async function proposeSchedule1() {
    setBusy(true);
    setError(null);
    try {
      setSchedule1(await api.post<ScheduleOne>(`/api/runs/${run.id}/schedule-1/propose`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not build the worksheet');
    } finally {
      setBusy(false);
    }
  }

  async function confirmLine(itemId: number) {
    setBusy(true);
    setError(null);
    try {
      setSchedule1(
        await api.post<ScheduleOne>(`/api/runs/${run.id}/schedule-1/${itemId}/confirm`, {}),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not confirm that line');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Stack spacing={1}>
      {error && (
        <Alert severity="error" onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {/* --- The working trial balance ---
          First, because every figure below is derived from it. "Where did that number
          come from" should be answerable on the screen rather than only by opening the
          workbook. */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Working trial balance
          </Typography>
          {working && !working.balances && (
            <Chip size="small" color="error" label="does not balance" sx={{ mr: 1 }} />
          )}
        </AccordionSummary>
        <AccordionDetails>
          {working === null ? null : (
            <>
              {!working.has_unadjusted && (
                <Alert severity="info" sx={{ mb: 2 }}>
                  No client trial balance was imported, so the unadjusted columns are nil
                  and the adjusted column is this run's entries alone. Import one on the
                  Chart &amp; periods page to see the movement.
                </Alert>
              )}
              {working.notes.map((note) => (
                <Alert key={note} severity="warning" sx={{ mb: 1 }}>
                  {note}
                </Alert>
              ))}
              <TableContainer sx={{ maxHeight: 420 }}>
                <Table size="small" stickyHeader>
                  <TableHead>
                    <TableRow>
                      <TableCell>Account</TableCell>
                      <TableCell align="right">Unadjusted Dr</TableCell>
                      <TableCell align="right">Unadjusted Cr</TableCell>
                      <TableCell align="right">Adjustments Dr</TableCell>
                      <TableCell align="right">Adjustments Cr</TableCell>
                      <TableCell align="right">Adjusted Dr</TableCell>
                      <TableCell align="right">Adjusted Cr</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {working.lines.map((line) => (
                      <TableRow
                        key={line.account_code}
                        // A line this run moved is the one worth looking at.
                        sx={{ fontWeight: line.was_adjusted ? 600 : 400 }}
                      >
                        <TableCell>
                          {line.account_code} {line.account_name}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.unadjusted_debit)}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.unadjusted_credit)}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.adjustment_debit)}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.adjustment_credit)}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.adjusted_debit)}
                        </TableCell>
                        <TableCell align="right">
                          {formatMoney(line.adjusted_credit)}
                        </TableCell>
                      </TableRow>
                    ))}
                    <TableRow>
                      <TableCell sx={{ fontWeight: 600 }}>Total</TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.unadjusted_debit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.unadjusted_credit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.adjustment_debit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.adjustment_credit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.adjusted_debit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(working.adjusted_credit)}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
              </TableContainer>
              {!working.balances && (
                <Alert severity="error" sx={{ mt: 2 }}>
                  Out by {formatMoney(working.out_by)}. Nothing below this can be relied
                  on until it foots.
                </Alert>
              )}
            </>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- Schedule 1 --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <ReceiptLongIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Schedule 1 — income for tax purposes
          </Typography>
          {schedule1 && !schedule1.is_complete && schedule1.unconfirmed_count > 0 && (
            <Chip
              size="small"
              color="warning"
              label={`${schedule1.unconfirmed_count} unconfirmed`}
              sx={{ mr: 1 }}
            />
          )}
        </AccordionSummary>
        <AccordionDetails>
          {schedule1 === null ? null : (
            <>
              <Alert
                severity={schedule1.is_complete ? 'success' : 'warning'}
                sx={{ mb: 2 }}
              >
                {schedule1.status}
              </Alert>

              {schedule1.items.length === 0 ? (
                <Stack spacing={1} alignItems="flex-start">
                  <Typography variant="body2" color="text.secondary">
                    The worksheet lays out the standard reconciling lines and proposes what
                    it can from the trial balance. Every figure is a suggestion until you
                    confirm it.
                  </Typography>
                  {canManage && (
                    <Button variant="outlined" disabled={busy} onClick={() => void proposeSchedule1()}>
                      Build the worksheet
                    </Button>
                  )}
                </Stack>
              ) : (
                <>
                  <Table size="small">
                    <TableHead>
                      <TableRow>
                        <TableCell>Line</TableCell>
                        <TableCell align="right">Amount</TableCell>
                        <TableCell>Where it came from</TableCell>
                        <TableCell align="right">Status</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      <TableRow>
                        <TableCell sx={{ fontWeight: 600 }}>
                          Net income per the financial statements
                        </TableCell>
                        <TableCell align="right" sx={{ fontWeight: 600 }}>
                          {formatMoney(schedule1.accounting_income)}
                        </TableCell>
                        <TableCell colSpan={2} sx={{ color: 'text.secondary' }}>
                          From the adjusted trial balance
                        </TableCell>
                      </TableRow>
                      {schedule1.items.map((item) => (
                        <TableRow
                          key={item.id}
                          sx={{
                            // An unconfirmed figure is visibly unconfirmed. This is the
                            // whole point of the panel.
                            opacity: item.is_confirmed || !Number(item.amount) ? 1 : 0.75,
                          }}
                        >
                          <TableCell>
                            <Tooltip title={item.guidance || ''}>
                              <span>
                                {item.is_addition ? 'Add: ' : 'Deduct: '}
                                {item.label}
                              </span>
                            </Tooltip>
                          </TableCell>
                          <TableCell align="right">
                            {formatMoney(item.amount)}
                            {/* An overridden line is not the same as a confirmed one —
                                somebody looked at the proposal and disagreed, and that
                                is the line a reviewer should read first. */}
                            {item.is_overridden && (
                              <Typography
                                variant="caption"
                                color="text.secondary"
                                display="block"
                                sx={{ textDecoration: 'line-through' }}
                              >
                                {formatMoney(item.proposed_amount ?? '0')}
                              </Typography>
                            )}
                          </TableCell>
                          <TableCell sx={{ color: 'text.secondary', fontSize: '0.8rem' }}>
                            {item.basis}
                          </TableCell>
                          <TableCell align="right">
                            {item.is_confirmed ? (
                              <Tooltip
                                title={`Confirmed by ${item.confirmed_by_email ?? 'a reviewer'}`}
                              >
                                <CheckCircleIcon fontSize="small" color="success" />
                              </Tooltip>
                            ) : Number(item.amount) ? (
                              canManage ? (
                                <Button
                                  size="small"
                                  disabled={busy}
                                  onClick={() => void confirmLine(item.id)}
                                >
                                  Confirm
                                </Button>
                              ) : (
                                <Chip size="small" color="warning" label="not confirmed" />
                              )
                            ) : (
                              <Typography variant="caption" color="text.secondary">
                                nil
                              </Typography>
                            )}
                          </TableCell>
                        </TableRow>
                      ))}
                      <TableRow>
                        <TableCell sx={{ fontWeight: 700 }}>
                          Income for tax purposes
                          {!schedule1.is_complete && ' (provisional)'}
                        </TableCell>
                        <TableCell align="right" sx={{ fontWeight: 700 }}>
                          {formatMoney(schedule1.income_for_tax)}
                        </TableCell>
                        <TableCell colSpan={2} />
                      </TableRow>
                    </TableBody>
                  </Table>
                  {canManage && (
                    <Button
                      size="small"
                      sx={{ mt: 1 }}
                      disabled={busy}
                      onClick={() => void proposeSchedule1()}
                    >
                      Re-propose unconfirmed lines
                    </Button>
                  )}
                </>
              )}
            </>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- Schedule 8 --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <AccountBalanceIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Schedule 8 — capital cost allowance
            {schedule8?.pools.length ? ` (${schedule8.pools.length})` : ''}
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          {schedule8 === null || schedule8.pools.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              No CCA pools for this period. Set them up on the Chart &amp; periods page —
              they roll forward from year to year once they exist.
            </Typography>
          ) : (
            <>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Class</TableCell>
                    <TableCell align="right">Opening UCC</TableCell>
                    <TableCell align="right">Additions</TableCell>
                    <TableCell align="right">Disposals</TableCell>
                    <TableCell align="right">Rate</TableCell>
                    <TableCell align="right">Maximum</TableCell>
                    <TableCell align="right">Claimed</TableCell>
                    <TableCell align="right">Closing UCC</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {schedule8.pools.map((pool) => (
                    <TableRow key={pool.id}>
                      <TableCell>
                        {pool.class_code}
                        {pool.is_negative && (
                          <Tooltip title="Disposals exceeded the pool. Whether this is recapture or a terminal loss is your call.">
                            <Chip size="small" color="warning" label="negative" sx={{ ml: 1 }} />
                          </Tooltip>
                        )}
                      </TableCell>
                      <TableCell align="right">{formatMoney(pool.opening_ucc)}</TableCell>
                      <TableCell align="right">{formatMoney(pool.additions)}</TableCell>
                      <TableCell align="right">{formatMoney(pool.disposals)}</TableCell>
                      <TableCell align="right">{pool.rate_percent}%</TableCell>
                      <TableCell align="right">{formatMoney(pool.maximum_cca)}</TableCell>
                      <TableCell align="right">{formatMoney(pool.cca_claimed)}</TableCell>
                      <TableCell align="right">{formatMoney(pool.closing_ucc)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              {schedule8.claimed_less_than_maximum && (
                <Alert severity="info" sx={{ mt: 1 }}>
                  Less than the maximum is being claimed — a deliberate decision, recorded
                  here so next year&apos;s opening UCC reflects it.
                </Alert>
              )}
              <Typography variant="caption" color="text.secondary" sx={{ mt: 1, display: 'block' }}>
                {schedule8.first_year_note}
              </Typography>
            </>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- GIFI --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            GIFI trial balance
          </Typography>
          {gifi && !gifi.is_complete && (
            <Chip size="small" color="warning" label={`${gifi.unmapped.length} unmapped`} sx={{ mr: 1 }} />
          )}
        </AccordionSummary>
        <AccordionDetails>
          {gifi === null ? null : (
            <>
              {!gifi.is_complete && (
                <Alert severity="warning" sx={{ mb: 2 }}>
                  <AlertTitle>Not every account has a GIFI code</AlertTitle>
                  These are <strong>not</strong> included in the totals below. Map them on
                  the Chart &amp; periods page: {gifi.unmapped.slice(0, 6).join(', ')}
                  {gifi.unmapped.length > 6 ? '…' : ''}
                </Alert>
              )}
              {gifi.groups.length > 0 && (
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>GIFI</TableCell>
                      <TableCell>Description</TableCell>
                      <TableCell align="right">Debit</TableCell>
                      <TableCell align="right">Credit</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {gifi.groups.map((group) => (
                      <TableRow key={group.code}>
                        <TableCell>{group.code}</TableCell>
                        <TableCell>
                          {group.label}
                          <Typography variant="caption" color="text.secondary" display="block">
                            {group.accounts.join(', ')}
                          </Typography>
                        </TableCell>
                        <TableCell align="right">{formatMoney(group.debit)}</TableCell>
                        <TableCell align="right">{formatMoney(group.credit)}</TableCell>
                      </TableRow>
                    ))}
                    {/* A trial balance that does not foot is the one thing worth
                        knowing before this goes anywhere near a tax package. */}
                    <TableRow>
                      <TableCell colSpan={2} sx={{ fontWeight: 600 }}>
                        Total
                        {!gifi.balances && (
                          <Chip
                            size="small"
                            color="error"
                            label="does not balance"
                            sx={{ ml: 1 }}
                          />
                        )}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(gifi.total_debit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(gifi.total_credit)}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
              )}
            </>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- The two watches --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <WarningAmberIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Year-end watches
          </Typography>
          {loan?.has_debit_balance && (
            <Chip size="small" color="warning" label="shareholder loan" sx={{ mr: 1 }} />
          )}
          {hst?.checked && !hst.agrees && (
            <Chip size="small" color="warning" label="HST" sx={{ mr: 1 }} />
          )}
        </AccordionSummary>
        <AccordionDetails>
          <Stack spacing={2}>
            <Box>
              <Typography variant="subtitle2">Shareholder loan</Typography>
              <Alert
                severity={
                  !loan?.checked ? 'info' : loan.has_debit_balance ? 'warning' : 'success'
                }
                sx={{ mt: 0.5 }}
              >
                {loan?.summary ?? '—'}
              </Alert>
            </Box>
            <Box>
              <Typography variant="subtitle2">HST</Typography>
              <Alert
                severity={!hst?.checked ? 'info' : hst.agrees ? 'success' : 'warning'}
                sx={{ mt: 0.5 }}
              >
                {hst?.summary ?? '—'}
              </Alert>
            </Box>
          </Stack>
        </AccordionDetails>
      </Accordion>
    </Stack>
  );
}
