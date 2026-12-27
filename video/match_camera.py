"""Find the camera from known controller points seen in the clean plate.

	python match_camera.py [--points config/plate_points.json]

plate_points.json:
	{"image": "work/plate.png",
	 "points": [{"ref": "corner:back-left", "px": [412, 300]}, {"ref": "button:2", "px": [640, 410]}, ...]}

Point names (positions come from config/controller.json):
	corner:back-left | back-right | front-right | front-left    top face corners (front = player side)
	floor:back-left  | ...                                      the same corners on the floor
	button:ID                                                   centre of the top of a switch
	led:ID                                                      an LED on the top face
	or give "mm": [x, y, height] yourself instead of "ref"

The focal length is unknown, so it is searched: the pose is solved at each candidate and
the one with the lowest reprojection error wins. Writes config/camera.json and
work/overlay.png (the controller outline drawn over the plate). An error above 10 px at
1080p is reported, never hidden by changing the controller's dimensions.
"""

import argparse
import math
import os
import sys

import cv2
import numpy as np

import footlib as F

CORNERS = {"back-left": (0, 0), "back-right": (1, 0), "front-right": (1, 1), "front-left": (0, 1)}


def world(x, y, z):
	"""Controller mm (y toward the player) to the scene's right-handed mm (y away from the player)."""
	return [x, -y, z]


def resolve(point, controller):
	if "mm" in point:
		return world(*point["mm"])
	kind, _, name = point["ref"].partition(":")
	body = controller["body"]
	if kind in ("corner", "floor"):
		if name not in CORNERS:
			raise F.ConfigError("unknown corner \"%s\"" % point["ref"])
		cx, cy = CORNERS[name]
		return world(cx * body["w"], cy * body["d"], body["h"] if kind == "corner" else 0)
	buttons = F.button_map(controller)
	if kind in ("button", "led"):
		bid = int(name)
		if bid not in buttons:
			raise F.ConfigError("%s: no such button" % point["ref"])
		b = buttons[bid]
		if kind == "button":
			return world(b["x"], b["y"], body["h"] + b["height"])
		return world(b["led"]["x"], b["led"]["y"], body["h"])
	raise F.ConfigError("unknown point \"%s\"" % point["ref"])


def solve(obj, img, f, size):
	k = np.array([[f, 0, size[0] / 2.0], [0, f, size[1] / 2.0], [0, 0, 1]], dtype=np.float64)
	best = None
	for flag in (cv2.SOLVEPNP_SQPNP, cv2.SOLVEPNP_EPNP, cv2.SOLVEPNP_ITERATIVE):
		try:
			ok, rvec, tvec = cv2.solvePnP(obj, img, k, None, flags=flag)
		except cv2.error:
			continue
		if not ok:
			continue
		rvec, tvec = cv2.solvePnPRefineLM(obj, img, k, None, rvec, tvec)
		proj, _ = cv2.projectPoints(obj, rvec, tvec, k, None)
		err = np.linalg.norm(proj.reshape(-1, 2) - img, axis=1)
		if tvec[2] > 0 and (best is None or err.mean() < best[0]):
			best = (float(np.sqrt((err ** 2).mean())), rvec, tvec, k, err)
	return best


def outline(controller):
	"""Line segments (in scene mm) that sketch the controller."""
	body = controller["body"]
	w, d, h = body["w"], body["d"], body["h"]
	segs = []
	for z in (0, h):
		c = [world(0, 0, z), world(w, 0, z), world(w, d, z), world(0, d, z)]
		segs += [(c[i], c[(i + 1) % 4]) for i in range(4)]
	segs += [(world(x, y, 0), world(x, y, h)) for x in (0, w) for y in (0, d)]
	for b in controller["buttons"]:
		r, top = b["diameter"] / 2.0, h + b["height"]
		ring = [world(b["x"] + r * math.cos(a), b["y"] + r * math.sin(a), top) for a in np.linspace(0, 2 * math.pi, 25)]
		segs += list(zip(ring, ring[1:]))
	return segs


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--points", default=F.path("config", "plate_points.json"))
	p.add_argument("--controller", default=F.path("config", "controller.json"))
	p.add_argument("--out", default=F.path("config", "camera.json"))
	p.add_argument("--overlay", default=F.path("work", "overlay.png"))
	args = p.parse_args()

	controller = F.load_controller(args.controller)
	spec = F.load_json(args.points)
	image_path = spec["image"] if os.path.isabs(spec["image"]) else F.path(spec["image"])
	image = cv2.imread(image_path)
	if image is None:
		sys.exit("cannot read %s" % image_path)
	size = (image.shape[1], image.shape[0])
	if len(spec["points"]) < 4:
		sys.exit("need at least 4 points, 6 or more is better")
	obj = np.array([resolve(pt, controller) for pt in spec["points"]], dtype=np.float64)
	img = np.array([pt["px"] for pt in spec["points"]], dtype=np.float64)

	candidates = np.geomspace(0.4 * max(size), 4.0 * max(size), 80)
	results = [(f, solve(obj, img, f, size)) for f in candidates]
	results = [(f, r) for f, r in results if r is not None]
	if not results:
		sys.exit("no pose found: check the point names and pixel positions")
	f_best = min(results, key=lambda fr: fr[1][0])[0]
	for step in (0.02, 0.005, 0.001):
		for f in f_best * (1 + step * np.arange(-5, 6)):
			r = solve(obj, img, f, size)
			if r is not None and r[0] < solve(obj, img, f_best, size)[0]:
				f_best = float(f)
	rms, rvec, tvec, k, err = solve(obj, img, f_best, size)
	rot, _ = cv2.Rodrigues(rvec)

	scale = 1080.0 / min(size)
	result = {
		"width": size[0], "height": size[1], "focal_px": round(float(f_best), 2),
		"R": [[float(v) for v in row] for row in rot], "t": [float(v) for v in tvec.ravel()],
		"reprojection_rms_px": round(rms, 2), "reprojection_max_px": round(float(err.max()), 2),
		"reprojection_rms_px_at_1080p": round(rms * scale, 2),
		"points": [{"name": pt.get("ref", "mm"), "error_px": round(float(e), 2)} for pt, e in zip(spec["points"], err)],
	}
	F.save_json(args.out, result)

	for a, b in outline(controller):
		pts, _ = cv2.projectPoints(np.array([a, b], dtype=np.float64), rvec, tvec, k, None)
		pa, pb = [tuple(int(round(v)) for v in q) for q in pts.reshape(-1, 2)]
		cv2.line(image, pa, pb, (60, 220, 60), 2, cv2.LINE_AA)
	for (x, y), e in zip(img, err):
		cv2.circle(image, (int(round(x)), int(round(y))), 7, (0, 0, 255), 2, cv2.LINE_AA)
	os.makedirs(os.path.dirname(os.path.abspath(args.overlay)), exist_ok=True)
	cv2.imwrite(args.overlay, image)

	print("focal %.0f px, reprojection error %.2f px rms (%.2f at 1080p), worst point %.2f px" % (
		f_best, rms, rms * scale, err.max()))
	print("wrote %s and %s" % (os.path.relpath(args.out, F.ROOT), os.path.relpath(args.overlay, F.ROOT)))
	if rms * scale > 10:
		print("WARNING: above 10 px. The points or the controller's dimensions do not agree with the picture.")
		for pt in sorted(result["points"], key=lambda q: -q["error_px"])[:4]:
			print("  %s: %.1f px" % (pt["name"], pt["error_px"]))
		sys.exit(2)


if __name__ == "__main__":
	main()
