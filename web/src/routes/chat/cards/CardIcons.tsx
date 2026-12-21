import type { CardIconName } from '../../../chat/cards/cardModel';
import {
  ArrowIcon,
  CheckIcon,
  CrossIcon,
  GearIcon,
  PencilIcon,
  SearchIcon,
  StopIcon,
  TrashIcon,
  glyph,
} from '../ChatIcons';

const AddIcon = glyph([
  '',
  '',
  '.......##',
  '.......##',
  '.......##',
  '.......##',
  '..############',
  '..############',
  '.......##',
  '.......##',
  '.......##',
  '.......##',
]);

const AttachFileIcon = glyph([
  '',
  '.......####',
  '......#....#',
  '......#.##.#',
  '......#.#..#',
  '......#.#..#',
  '......#.#..#',
  '......#.#..#',
  '......#.#..#',
  '......#.#..#',
  '......#....#',
  '.......####',
]);

const DownloadIcon = glyph([
  '',
  '.......##',
  '.......##',
  '.......##',
  '.......##',
  '...##..##..##',
  '....##.##.##',
  '.....######',
  '......####',
  '.......##',
  '',
  '..#..........#',
  '..############',
]);

const ErrorIcon = glyph([
  '',
  '.....######',
  '...##......##',
  '..#....##....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '.#............#',
  '..#....##....#',
  '...##......##',
  '.....######',
]);

const FolderIcon = glyph([
  '',
  '',
  '.#####',
  '.#....#',
  '.##############',
  '.#............#',
  '.#............#',
  '.#............#',
  '.#............#',
  '.#............#',
  '.#............#',
  '.##############',
]);

const HelpIcon = glyph([
  '',
  '.....######',
  '...##......##',
  '..#...####...#',
  '.#...##..##...#',
  '.#.......##...#',
  '.#......##....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '..#..........#',
  '...##..##..##',
  '.....######',
]);

const InfoIcon = glyph([
  '',
  '.....######',
  '...##......##',
  '..#....##....#',
  '.#............#',
  '.#....###.....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '.#.....##.....#',
  '..#...####...#',
  '...##......##',
  '.....######',
]);

const LockIcon = glyph([
  '',
  '.....####',
  '....#....#',
  '...#......#',
  '...#......#',
  '...#......#',
  '..##########',
  '..##########',
  '..####..####',
  '..####..####',
  '..##########',
  '..##########',
]);

const PlayIcon = glyph([
  '',
  '....#',
  '....##',
  '....###',
  '....####',
  '....#####',
  '....######',
  '....#####',
  '....####',
  '....###',
  '....##',
  '....#',
]);

const RefreshIcon = glyph([
  '',
  '.....######.#',
  '...##......##',
  '..#.......###',
  '.#',
  '.#',
  '.#',
  '.#............#',
  '..#..........#',
  '...##......##',
  '.....######',
]);

const StarIcon = glyph([
  '',
  '.......##',
  '.......##',
  '......####',
  '......####',
  '.##############',
  '..############',
  '...##########',
  '....########',
  '....###..###',
  '...###....###',
  '...##......##',
]);

const WarningIcon = glyph([
  '',
  '.......##',
  '......####',
  '......#..#',
  '.....#.##.#',
  '.....#.##.#',
  '....#..##..#',
  '....#..##..#',
  '...#........#',
  '...#...##...#',
  '..#..........#',
  '..############',
]);

const CARD_ICON_GLYPHS: Record<CardIconName, ReturnType<typeof glyph>> = {
  add: AddIcon,
  arrowForward: ArrowIcon,
  attachFile: AttachFileIcon,
  check: CheckIcon,
  close: CrossIcon,
  delete: TrashIcon,
  download: DownloadIcon,
  edit: PencilIcon,
  error: ErrorIcon,
  folder: FolderIcon,
  help: HelpIcon,
  info: InfoIcon,
  lock: LockIcon,
  play: PlayIcon,
  refresh: RefreshIcon,
  search: SearchIcon,
  settings: GearIcon,
  star: StarIcon,
  stop: StopIcon,
  warning: WarningIcon,
};

/**
 * A card's `Icon` by name, from this bundled set; a name it does not have draws
 * nothing. Decorative unless the card gives it an `@accessibility` label.
 */
export function CardIcon({ name, label }: { name: string; label: string | undefined }) {
  if (!Object.hasOwn(CARD_ICON_GLYPHS, name)) return null;
  const Glyph = CARD_ICON_GLYPHS[name as CardIconName];
  return label === undefined ? (
    <span className="card-icon" aria-hidden="true">
      <Glyph />
    </span>
  ) : (
    <span className="card-icon" role="img" aria-label={label}>
      <Glyph />
    </span>
  );
}
