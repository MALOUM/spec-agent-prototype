import { cn } from "../../../lib/cn";

const KEYWORD = /^(\s*)(Feature|Background|Scenario Outline|Scenario|Examples|Rule|Given|When|Then|And|But|\*)(:?)(.*)$/;

/** Affichage d'un texte Gherkin : mots-clés, étiquettes et tableaux mis en valeur. */
export function Gherkin({ text, muted }: { text: string; muted?: boolean }) {
  return (
    <pre
      className={cn(
        "overflow-x-auto rounded-lg border border-line bg-raised/50 px-4 py-3 font-mono text-[13px] leading-relaxed",
        muted && "opacity-60",
      )}
    >
      {text.split("\n").map((line, index) => {
        const trimmed = line.trim();
        let content: React.ReactNode = line || " ";
        if (trimmed.startsWith("@")) content = <span className="text-info">{line}</span>;
        else if (trimmed.startsWith("#")) content = <span className="text-faint">{line}</span>;
        else if (trimmed.startsWith("|")) content = <span className="text-muted">{line}</span>;
        else {
          const match = KEYWORD.exec(line);
          if (match) {
            content = (
              <>
                {match[1]}
                <span className="font-semibold text-accent">
                  {match[2]}
                  {match[3]}
                </span>
                {match[4]}
              </>
            );
          }
        }
        return <div key={index}>{content}</div>;
      })}
    </pre>
  );
}
