import CortexChat from "./CortexChat";

// The full-page "Cortex" menu screen: the same chat (Chat + Details), styled after
// the Cortex bundle's index.html, shown as a page instead of the corner pop-up.
// isSuperAdmin unlocks the API-endpoint rows on the Details screen.
export default function CortexScreen({ user }) {
  const admin = (user?.user_type || "").toLowerCase() === "super admin"
             || (user?.user_type || "").toLowerCase() === "developer";
  return (
    <div className="page cx-page-wrap">
      <CortexChat variant="page" admin={admin} />
    </div>
  );
}
