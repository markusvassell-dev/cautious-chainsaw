/**
 * Correcting a prepared journal entry.
 *
 * The point of this dialog is that an accountant who disagrees with one line does not
 * have to throw away the whole entry. They change the line, split it, add one — and the
 * date, memo, citation and everything they did not touch survives.
 *
 * Three things it does deliberately:
 *
 * * **Shows the running debit and credit totals while you type.** An entry that does not
 *   balance is the most common mistake in this dialog, and finding out at save time is
 *   finding out too late.
 * * **Offers the client's chart rather than a free-text box.** Two spellings of one
 *   account is the problem a chart exists to solve; a plain text field would recreate it.
 * * **Reports the server's warnings after saving** instead of swallowing them. "This does
 *   not balance yet" and "that account is not on the chart" are things to say, not
 *   reasons to refuse the edit.
 */

import AddIcon from '@mui/icons-material/Add';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMemo, useState } from 'react';

import {
  api,
  type Account,
  type JournalEntry,
  type JournalEntryEditResult,
  type JournalLineInput,
} from '../api/client';

/** A line being edited. Amounts are strings so a half-typed "12." is not destroyed. */
interface DraftLine extends JournalLineInput {
  key: string;
}

function toDraft(entry: JournalEntry): DraftLine[] {
  return entry.lines.map((line, index) => ({
    key: `existing-${line.id}-${index}`,
    account_code: line.account_code,
    account_name: line.account_name,
    debit: line.debit && Number(line.debit) !== 0 ? line.debit : '',
    credit: line.credit && Number(line.credit) !== 0 ? line.credit : '',
    description: line.description,
  }));
}

function sum(lines: DraftLine[], side: 'debit' | 'credit'): number {
  return lines.reduce((total, line) => total + (Number.parseFloat(line[side]) || 0), 0);
}

export default function EntryEditor({
  entry,
  accounts,
  onClose,
  onSaved,
}: {
  entry: JournalEntry;
  accounts: Account[];
  onClose: () => void;
  onSaved: (result: JournalEntryEditResult) => void;
}) {
  const [entryDate, setEntryDate] = useState(entry.entry_date);
  const [memo, setMemo] = useState(entry.memo);
  const [lines, setLines] = useState<DraftLine[]>(() => toDraft(entry));
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const totals = useMemo(
    () => ({ debit: sum(lines, 'debit'), credit: sum(lines, 'credit') }),
    [lines],
  );
  const difference = Math.round((totals.debit - totals.credit) * 100) / 100;
  const balances = difference === 0;

  function update(key: string, changes: Partial<DraftLine>) {
    setLines((current) =>
      current.map((line) => (line.key === key ? { ...line, ...changes } : line)),
    );
  }

  function addLine() {
    setLines((current) => [
      ...current,
      {
        key: `new-${Date.now()}-${current.length}`,
        account_code: '',
        account_name: '',
        // Pre-fill the side that would bring the entry back into balance: it is almost
        // always why a line is being added.
        debit: difference < 0 ? Math.abs(difference).toFixed(2) : '',
        credit: difference > 0 ? difference.toFixed(2) : '',
        description: '',
      },
    ]);
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const result = await api.patch<JournalEntryEditResult>(
        `/api/journal-entries/${entry.id}`,
        {
          entry_date: entryDate,
          memo,
          note,
          lines: lines.map((line) => ({
            account_code: line.account_code,
            account_name: line.account_name,
            debit: line.debit || '0',
            credit: line.credit || '0',
            description: line.description,
          })),
        },
      );
      onSaved(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the correction');
    } finally {
      setSaving(false);
    }
  }

  const incomplete = lines.some(
    (line) =>
      (!line.account_code && !line.account_name) ||
      (!Number.parseFloat(line.debit) && !Number.parseFloat(line.credit)),
  );

  return (
    <Dialog open onClose={onClose} maxWidth="lg" fullWidth>
      <DialogTitle>Correct journal entry</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {error && <Alert severity="error">{error}</Alert>}

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <TextField
              label="Date"
              value={entryDate}
              onChange={(event) => setEntryDate(event.target.value)}
              placeholder="YYYY-MM-DD"
              sx={{ maxWidth: 200 }}
            />
            <TextField
              label="Memo"
              value={memo}
              onChange={(event) => setMemo(event.target.value)}
              fullWidth
            />
          </Stack>

          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ width: '38%' }}>Account</TableCell>
                <TableCell align="right" sx={{ width: 130 }}>
                  Debit
                </TableCell>
                <TableCell align="right" sx={{ width: 130 }}>
                  Credit
                </TableCell>
                <TableCell>Description</TableCell>
                <TableCell sx={{ width: 48 }} />
              </TableRow>
            </TableHead>
            <TableBody>
              {lines.map((line) => (
                <TableRow key={line.key}>
                  <TableCell>
                    <Autocomplete
                      size="small"
                      freeSolo
                      options={accounts}
                      getOptionLabel={(option) =>
                        typeof option === 'string' ? option : `${option.code} ${option.name}`
                      }
                      value={
                        accounts.find((account) => account.code === line.account_code) ?? null
                      }
                      inputValue={
                        line.account_code
                          ? `${line.account_code} ${line.account_name}`.trim()
                          : line.account_name
                      }
                      onInputChange={(_, value, reason) => {
                        // Only take free text when the user typed it; selecting an option
                        // is handled below with the real account attached.
                        if (reason === 'input') {
                          update(line.key, { account_name: value, account_code: '' });
                        }
                      }}
                      onChange={(_, value) => {
                        if (value && typeof value !== 'string') {
                          update(line.key, {
                            account_code: value.code,
                            account_name: value.name,
                          });
                        }
                      }}
                      renderInput={(params) => (
                        <TextField {...params} placeholder="Account" />
                      )}
                    />
                  </TableCell>
                  <TableCell>
                    <TextField
                      size="small"
                      value={line.debit}
                      onChange={(event) =>
                        update(line.key, { debit: event.target.value, credit: '' })
                      }
                      inputProps={{ style: { textAlign: 'right' } }}
                    />
                  </TableCell>
                  <TableCell>
                    <TextField
                      size="small"
                      value={line.credit}
                      onChange={(event) =>
                        update(line.key, { credit: event.target.value, debit: '' })
                      }
                      inputProps={{ style: { textAlign: 'right' } }}
                    />
                  </TableCell>
                  <TableCell>
                    <TextField
                      size="small"
                      fullWidth
                      value={line.description}
                      onChange={(event) =>
                        update(line.key, { description: event.target.value })
                      }
                    />
                  </TableCell>
                  <TableCell>
                    <IconButton
                      size="small"
                      disabled={lines.length === 1}
                      onClick={() =>
                        setLines((current) =>
                          current.filter((candidate) => candidate.key !== line.key),
                        )
                      }
                    >
                      <DeleteOutlineIcon fontSize="small" />
                    </IconButton>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          <Stack direction="row" spacing={2} alignItems="center">
            <Button size="small" startIcon={<AddIcon />} onClick={addLine}>
              Add line
            </Button>
            <Box sx={{ flexGrow: 1 }} />
            <Typography variant="body2">
              Debits <strong>{totals.debit.toFixed(2)}</strong>
            </Typography>
            <Typography variant="body2">
              Credits <strong>{totals.credit.toFixed(2)}</strong>
            </Typography>
            <Typography
              variant="body2"
              color={balances ? 'success.main' : 'error.main'}
              fontWeight={600}
            >
              {balances ? 'Balances' : `Out by ${difference.toFixed(2)}`}
            </Typography>
          </Stack>

          <TextField
            label="Why did this change?"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            placeholder="e.g. $50 of this is interest, not a bank charge."
            multiline
            minRows={2}
            fullWidth
          />

          {entry.review_status !== 'pending' && (
            <Alert severity="info">
              This entry was already {entry.review_status}. Saving a correction returns it to
              pending, because the earlier decision was about different figures.
            </Alert>
          )}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={() => void save()} disabled={saving || incomplete}>
          {saving ? 'Saving…' : 'Save correction'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
