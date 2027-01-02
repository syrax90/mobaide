export interface InstallCommand {
  label: string;
  command: string;
}

/**
 * The installer one-liners, always shown together. Not picked from the user
 * agent: the computer to install on is a different machine from the one that
 * runs this browser.
 */
export const INSTALL_COMMANDS: readonly InstallCommand[] = [
  { label: 'Linux / macOS', command: 'curl -fsSL https://get.mobaide.com/install.sh | bash' },
  { label: 'Windows (PowerShell)', command: 'irm https://get.mobaide.com/install.ps1 | iex' },
];
