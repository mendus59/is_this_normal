-- Notes on why citations were judged a stretch or improper: analysis rows of kind 'citation_note'.
ALTER TABLE analysis DROP CONSTRAINT IF EXISTS analysis_kind_check;
ALTER TABLE analysis ADD CONSTRAINT analysis_kind_check CHECK (kind IN (
    'summary', 'citation_check', 'authority_digest', 'analog_assessment', 'type_assessment',
    'score', 'verification', 'citation_use', 'overview', 'explanation', 'citation_note'));
