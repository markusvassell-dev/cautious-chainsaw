import ConstructionIcon from '@mui/icons-material/Construction';
import { Alert, Box, Paper, Stack, Typography } from '@mui/material';

import PageHeader from '../components/PageHeader';

/**
 * A page from the spec's information architecture that a later phase will build.
 *
 * These exist so the navigation shows the whole system from day one and so nobody
 * has to guess which phase owns which screen. They say plainly that they are not
 * built — an empty screen that looks functional is worse than an honest placeholder.
 */
export default function Placeholder({
  title,
  description,
  phase,
  delivers,
}: {
  title: string;
  description: string;
  phase: string;
  delivers: string[];
}) {
  return (
    <Box>
      <PageHeader title={title} description={description} />
      <Alert severity="info" icon={<ConstructionIcon />} sx={{ mb: 3 }}>
        Not built yet — scheduled for <strong>{phase}</strong>.
      </Alert>
      <Paper variant="outlined" sx={{ p: 3 }}>
        <Typography variant="subtitle2" gutterBottom>
          What this page will do
        </Typography>
        <Stack component="ul" spacing={0.5} sx={{ pl: 3, m: 0 }}>
          {delivers.map((item) => (
            <Typography component="li" variant="body2" color="text.secondary" key={item}>
              {item}
            </Typography>
          ))}
        </Stack>
      </Paper>
    </Box>
  );
}
