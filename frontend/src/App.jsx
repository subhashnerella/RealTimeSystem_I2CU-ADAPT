import React, { useState, useEffect } from "react";
import { CameraProvider } from "./context/CameraContext";
import { authAPI, userAPI } from "./services/api";
import Header from "./components/Header";
import DualCameraView from "./components/DualCameraView";
import Settings from "./components/Settings";
import "./App.css";

// Development preview only: with VITE_SKIP_AUTH=true in frontend/.env.development.local,
// `npm run dev:react` shows the app without a backend. Builds never include this.
const SKIP_AUTH_FOR_PREVIEW =
  import.meta.env.DEV && import.meta.env.VITE_SKIP_AUTH === "true";

function App() {
  const [currentView, setCurrentView] = useState("cameras");
  const [isAuthorized, setIsAuthorized] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [username, setUsername] = useState("");
  const [authError, setAuthError] = useState("");
  const [allowedUsers, setAllowedUsers] = useState([]); // Default fallback

  useEffect(() => {
    if (SKIP_AUTH_FOR_PREVIEW) {
      setUsername("preview");
      setIsAuthorized(true);
      setIsLoading(false);
      return;
    }
    loadAllowedUsers();
  }, []);

  const loadAllowedUsers = async () => {
    setIsLoading(true);

    try {
      // Load allowed users from MongoDB via backend API
      const response = await userAPI.getAllowedUsers();
      const users = response.users || [];
      console.log("Loaded allowed users from MongoDB:", users);
      
      if (users.length === 0) {
        console.warn("No users returned from MongoDB, using defaults");
        const defaultUsers = ["labadmin"];
        setAllowedUsers(defaultUsers);
        await checkAuthorizationWithUsers(defaultUsers);
      } else {
        setAllowedUsers(users);
        // After users are loaded, check authorization
        await checkAuthorizationWithUsers(users);
      }
    } catch (error) {
      console.error("Failed to load allowed users from MongoDB:", error);
      // Use default users if loading fails
      const defaultUsers = ["labadmin"];
      setAllowedUsers(defaultUsers);
      await checkAuthorizationWithUsers(defaultUsers);
    }
  };

  const checkAuthorizationWithUsers = async (usersList) => {
    try {
      const response = await authAPI.getUsername();
      const fetchedUsername = response.username;
      console.log("Fetched username:", fetchedUsername);
      console.log("Checking against allowed users:", usersList);
      setUsername(fetchedUsername);

      if (usersList.includes(fetchedUsername.toLowerCase())) {
        setIsAuthorized(true);
        setAuthError("");
        console.log(" User authorized");
      } else {
        setIsAuthorized(false);
        setAuthError("Access Denied: User not authorized");
        console.log(" User not authorized");
      }
    } catch (error) {
      console.error("Authorization check failed:", error);
      setIsAuthorized(false);
      setAuthError("Failed to verify user credentials");
    } finally {
      setIsLoading(false);
    }
  };

  // Show loading state while loading users and checking authorization
  if (isLoading) {
    return (
      <div className="app">
        <div className="auth-container">
          <div className="auth-panel loading">
            <div className="spinner-large"></div>
            <h2>Loading...</h2>
            <p>Loading allowed users from database and verifying access</p>
          </div>
        </div>
      </div>
    );
  }

  // Show unauthorized state
  if (!isAuthorized) {
    return (
      <div className="app">
        <div className="auth-container">
          <div className="auth-panel unauthorized">
            <div className="unauthorized-icon">🚫</div>
            <h2>Access Denied</h2>
            <p className="auth-error-message">{authError}</p>
            {username && (
              <p className="username-display">
                User: <strong>{username}</strong>
              </p>
            )}
            <p className="contact-info">
              Please contact the Study Team to request access.
            </p>
            <button className="btn-retry" onClick={loadAllowedUsers}>
              Retry Authorization
            </button>
          </div>
        </div>
      </div>
    );
  }

  // Show main app if authorized
  return (
    <CameraProvider>
      <div className="app">
        <Header username={username} />

        <main className="main-content">
          {currentView === "cameras" && (
            <DualCameraView
              currentView={currentView}
              setCurrentView={setCurrentView}
            />
          )}

          {currentView === "settings" && (
            <Settings onBack={() => setCurrentView("cameras")} />
          )}
        </main>
      </div>
    </CameraProvider>
  );
}

export default App;
