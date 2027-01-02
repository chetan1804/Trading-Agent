import { useEffect, useState } from "react";

export const SECTION_IDS = ["overview", "portfolio", "execution", "automation", "backtesting", "research"] as const;

/** The section scrolled past 30% of the viewport, for highlighting the sidebar link. */
export function useActiveSection() {
  const [activeSection, setActiveSection] = useState("overview");

  useEffect(() => {
    const updateActiveSection = () => {
      const marker = window.innerHeight * 0.3;
      const visibleSections = SECTION_IDS.filter((sectionId) => {
        const section = document.getElementById(sectionId);
        return section && section.getBoundingClientRect().top <= marker;
      });
      let currentSection: string = visibleSections[visibleSections.length - 1] ?? "overview";
      // Portfolio and execution sit side by side, so the link clicked decides between them.
      const hashSection = window.location.hash.slice(1);
      if (hashSection === "portfolio" || hashSection === "execution") {
        const hashTarget = document.getElementById(hashSection);
        const currentTarget = document.getElementById(currentSection);
        if (
          hashTarget &&
          currentTarget &&
          Math.abs(hashTarget.getBoundingClientRect().top - currentTarget.getBoundingClientRect().top) < 1
        ) {
          currentSection = hashSection;
        }
      }
      setActiveSection(currentSection);
    };

    updateActiveSection();
    window.addEventListener("scroll", updateActiveSection, { passive: true });
    window.addEventListener("hashchange", updateActiveSection);
    return () => {
      window.removeEventListener("scroll", updateActiveSection);
      window.removeEventListener("hashchange", updateActiveSection);
    };
  }, []);

  return activeSection;
}
