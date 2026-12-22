import {
  Activity,
  FileText,
  LayoutDashboard,
  LogOut,
  Menu,
  MessageSquareText,
  Moon,
  ScrollText,
  Sun,
  User as UserIcon,
  Users,
  X,
} from "lucide-react";
import { type ReactNode, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { useAuth, useUser } from "../auth/AuthContext";
import { cn } from "../lib/cn";

const THEME_KEY = "spec-agent-theme";

function useTheme(): [boolean, () => void] {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const toggle = () => {
    const next = !dark;
    document.documentElement.classList.toggle("dark", next);
    try {
      localStorage.setItem(THEME_KEY, next ? "dark" : "light");
    } catch {
      /* stockage indisponible : le choix vaut pour cette page */
    }
    setDark(next);
  };
  return [dark, toggle];
}

function NavItem({ to, icon, children, end }: { to: string; icon: ReactNode; children: ReactNode; end?: boolean }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cn(
          "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
          isActive ? "bg-accent-soft text-accent" : "text-muted hover:bg-raised hover:text-ink",
        )
      }
    >
      {icon}
      {children}
    </NavLink>
  );
}

export function Layout() {
  const user = useUser();
  const { logout } = useAuth();
  const [dark, toggleTheme] = useTheme();
  const location = useLocation();
  // Le menu mobile se referme de lui-même dès que l'on change d'écran.
  const [menuPath, setMenuPath] = useState<string | null>(null);
  const menuOpen = menuPath === location.pathname;

  const icon = "size-[18px] shrink-0";
  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[16.5rem_1fr]">
      <a
        href="#contenu"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-lg focus:bg-surface focus:px-3 focus:py-2 focus:shadow-pop"
      >
        Aller au contenu
      </a>

      <header className="sticky top-0 z-30 flex items-center justify-between border-b border-line bg-surface/90 px-4 py-3 backdrop-blur lg:hidden">
        <div className="flex items-center gap-2.5 font-semibold tracking-tight">
          <span className="grid size-8 place-items-center rounded-lg bg-accent text-on-accent">
            <FileText className="size-4" aria-hidden />
          </span>
          Spec Agent
        </div>
        <button
          type="button"
          aria-label={menuOpen ? "Fermer le menu" : "Ouvrir le menu"}
          aria-expanded={menuOpen}
          onClick={() => setMenuPath(menuOpen ? null : location.pathname)}
          className="grid size-9 place-items-center rounded-lg text-muted hover:bg-raised"
        >
          {menuOpen ? <X className="size-5" aria-hidden /> : <Menu className="size-5" aria-hidden />}
        </button>
      </header>

      <aside
        className={cn(
          "z-20 flex-col border-r border-line bg-surface px-3 py-4 lg:sticky lg:top-0 lg:flex lg:h-screen",
          menuOpen ? "fixed inset-x-0 top-[57px] bottom-0 flex animate-fade" : "hidden",
        )}
      >
        <div className="mb-6 hidden items-center gap-2.5 px-3 font-semibold tracking-tight lg:flex">
          <span className="grid size-8 place-items-center rounded-lg bg-accent text-on-accent">
            <FileText className="size-4" aria-hidden />
          </span>
          Spec Agent
        </div>

        <nav aria-label="Navigation principale" className="flex flex-1 flex-col gap-1 overflow-y-auto">
          <NavItem to="/" end icon={<LayoutDashboard className={icon} aria-hidden />}>
            Spécifications
          </NavItem>
          <NavItem to="/templates" icon={<ScrollText className={icon} aria-hidden />}>
            Templates
          </NavItem>
          <p className="mt-5 mb-1 px-3 text-xs font-medium tracking-wide text-faint uppercase">Agent</p>
          <NavItem to="/prompts" icon={<MessageSquareText className={icon} aria-hidden />}>
            Prompts
          </NavItem>
          <NavItem to="/observabilite" icon={<Activity className={icon} aria-hidden />}>
            Observabilité
          </NavItem>
          {user.role === "admin" && (
            <>
              <p className="mt-5 mb-1 px-3 text-xs font-medium tracking-wide text-faint uppercase">Administration</p>
              <NavItem to="/comptes" icon={<Users className={icon} aria-hidden />}>
                Comptes
              </NavItem>
            </>
          )}
        </nav>

        <div className="mt-4 space-y-1 border-t border-line pt-3">
          <NavItem to="/compte" icon={<UserIcon className={icon} aria-hidden />}>
            <span className="min-w-0">
              <span className="block truncate">{user.display_name}</span>
              <span className="block truncate text-xs font-normal text-faint">{user.email}</span>
            </span>
          </NavItem>
          <button
            type="button"
            onClick={toggleTheme}
            className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-muted hover:bg-raised hover:text-ink"
          >
            {dark ? <Sun className={icon} aria-hidden /> : <Moon className={icon} aria-hidden />}
            {dark ? "Thème clair" : "Thème sombre"}
          </button>
          <button
            type="button"
            onClick={() => void logout()}
            className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-muted hover:bg-raised hover:text-ink"
          >
            <LogOut className={icon} aria-hidden />
            Se déconnecter
          </button>
        </div>
      </aside>

      <main id="contenu" className="min-w-0 px-4 py-6 sm:px-8 lg:py-8">
        <div className="mx-auto max-w-6xl animate-fade">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
