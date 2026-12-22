import { describe, expect, it } from "vitest";
import { LOGIN_POSE_IMAGES, loginLookImage, loginPoseInput } from "./login-poses";

describe("login pose images", () => {
  it("lists the default pose, nine gaze directions, typing, covered and revealed once each", () => {
    expect(LOGIN_POSE_IMAGES).toHaveLength(13);
    expect(new Set(LOGIN_POSE_IMAGES).size).toBe(13);
    expect(LOGIN_POSE_IMAGES.filter((name) => name.startsWith("look-"))).toHaveLength(9);
  });

  it("maps every gaze image back to its own direction", () => {
    for (const name of LOGIN_POSE_IMAGES.filter((image) => image.startsWith("look-"))) {
      const { gaze } = loginPoseInput(name);
      expect(loginLookImage(gaze!.x, gaze!.y)).toBe(name);
    }
    expect(loginLookImage(0.6, 0.6)).toBe("look-right-up");
    expect(loginLookImage(-0.4, -0.6)).toBe("look-center-down");
    expect(loginLookImage(Number.NaN, 9)).toBe("look-center-up");
    expect(loginPoseInput("revealed")).toEqual({ covered: true, revealed: true });
  });
});
