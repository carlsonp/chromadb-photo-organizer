import os
import random
import subprocess
from pathlib import Path

import chromadb
import humanize
import numpy as np
import umap
from chromadb.utils.data_loaders import ImageLoader
from chromadb.utils.embedding_functions import OpenCLIPEmbeddingFunction
from flask_compress import Compress
from PIL import Image
from PIL.ExifTags import TAGS
from redis import Redis
from rq import Queue
from utility import cosine_sim, get_imgs, normalize, weighted_mean
from worker_jobs import (convert_gif_to_mp4, convert_gif_to_webm,
                         convert_mp4_to_webm, convert_webm_to_mp4,
                         extract_images_videos, generate_captions,
                         organize_files)

from flask import Flask, redirect, render_template, request, url_for

q = Queue(connection=Redis(host="valkey", port=6379))

embedding_function = OpenCLIPEmbeddingFunction()

STATIC_IMAGE_ROOT = Path("/static/images").resolve()


def is_static_image(value):
    """Return True only if value resolves to an existing file under /static/images.

    Resolving first neutralizes traversal tricks like '/static/../etc/passwd'
    and symlinks that would otherwise pass a naive startswith('/static') check.
    """
    if not value:
        return False
    try:
        resolved = Path(value).resolve()
    except (OSError, RuntimeError):
        return False
    return resolved.is_file() and resolved.is_relative_to(STATIC_IMAGE_ROOT)


def create_app():
    app = Flask(__name__, instance_relative_config=True, static_folder="/static/")
    Compress(app)

    @app.route("/")
    def homepage():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer", embedding_function=embedding_function
            )

            image_bytes = 0
            breakdownbyextensiondict = {}
            for f in Path("/static/images/").glob("**/*"):
                if f.is_file():
                    if f.suffix in breakdownbyextensiondict:
                        breakdownbyextensiondict[f.suffix] += f.stat().st_size
                    else:
                        breakdownbyextensiondict[f.suffix] = f.stat().st_size
                    image_bytes += f.stat().st_size

            breakdownbyextensionlist = []
            for key, value in breakdownbyextensiondict.items():
                breakdownbyextensionlist.append(f"{key}: {humanize.naturalsize(value)}")

            liked = collection.get(
                include=["metadatas"],
                where={"favoritecount": {"$gte": 1}},
            )

            disliked = collection.get(
                include=["metadatas"],
                where={"favoritecount": {"$lte": -1}},
            )

            liked_meta = liked["metadatas"]
            disliked_meta = disliked["metadatas"]

            num_liked_images = len(liked_meta)
            num_disliked_images = len(disliked_meta)
            total_positive_votes = sum(m.get("favoritecount", 0) for m in liked_meta)
            total_negative_votes = sum(m.get("favoritecount", 0) for m in disliked_meta)

            return render_template(
                "index.html",
                numberimages=collection.count(),
                imagesize=humanize.naturalsize(image_bytes),
                breakdownbyextensionlist=breakdownbyextensionlist,
                upvotes=f"{total_positive_votes} total upvotes across {num_liked_images} images",
                downvotes=f"{total_negative_votes} total downvotes across {num_disliked_images} images",
            )
        except Exception as e:
            app.logger.error(e)
            return "Failure on homepage"

    @app.route("/health")
    def health():
        return "Ok"

    @app.route("/index")
    def index():
        try:
            if (
                os.environ.get("ORGANIZE_FILES")
                and os.environ.get("ORGANIZE_FILES").lower() == "true"
            ):
                q.enqueue(organize_files)

            if (
                os.environ.get("CONVERT_GIF_TO_MP4")
                and os.environ.get("CONVERT_GIF_TO_MP4").lower() == "true"
            ):
                q.enqueue(convert_gif_to_mp4)

            if (
                os.environ.get("CONVERT_GIF_TO_WEBM")
                and os.environ.get("CONVERT_GIF_TO_WEBM").lower() == "true"
            ):
                q.enqueue(convert_gif_to_webm)

            if (
                os.environ.get("CONVERT_WEBM_TO_MP4")
                and os.environ.get("CONVERT_WEBM_TO_MP4").lower() == "true"
            ):
                q.enqueue(convert_webm_to_mp4)

            if (
                os.environ.get("CONVERT_MP4_TO_WEBM")
                and os.environ.get("CONVERT_MP4_TO_WEBM").lower() == "true"
            ):
                q.enqueue(convert_mp4_to_webm)

            q.enqueue(extract_images_videos)

            if (
                os.environ.get("GENERATE_CAPTIONS")
                and os.environ.get("GENERATE_CAPTIONS").lower() == "true"
            ):
                q.enqueue(generate_captions)

            return render_template("indeximages.html")
        except Exception as e:
            app.logger.error(e)
            return "Failure indexing"

    @app.route("/search", methods=["GET", "POST"])
    def search():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=ImageLoader(),
            )

            query = request.values.get("search")
            try:
                page = int(request.values.get("page", 1))
            except (TypeError, ValueError):
                page = 1
            # clamp so negative/zero pages can't produce negative slice
            # indices, which silently return wrong or empty results
            page = max(1, page)
            per_page = 8 # number of images per search result page
            max_results = 40 # fetch up to 5 pages worth

            retrieved = collection.query(
                query_texts=[query],
                include=["metadatas", "uris"],
                n_results=max_results,
            )

            # Slice the results for the current page
            all_ids = retrieved["ids"][0]
            all_uris = retrieved["uris"][0]
            all_metadatas = retrieved["metadatas"][0]

            start = (page - 1) * per_page
            end = start + per_page
            total_pages = (len(all_ids) + per_page - 1) // per_page

            return render_template(
                "results.html",
                ids=all_ids[start:end],
                imageuris=all_uris[start:end],
                metadatas=all_metadatas[start:end],
                query=query,
                page=page,
                total_pages=total_pages,
                has_prev=page > 1,
                has_next=page < total_pages,
            )

        except Exception as e:
            app.logger.error(e)
            return "Failure searching"

    @app.route("/tasks")
    def tasks():
        return render_template("tasks.html", tasks=q.jobs)

    @app.route("/addtag", methods=["POST"])
    def addtag():
        try:
            # adds a tag to chromadb
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer", embedding_function=embedding_function
            )

            retrieved = collection.get(ids=[request.form["id"]], include=["metadatas"])
            if not retrieved["ids"]:
                return "Image not found"

            new_tag = request.form["tag"].strip()
            if not new_tag or "," in new_tag:
                return "Tag cannot be empty or contain commas"

            # compare and store as discrete tokens so tags can't be
            # substrings of one another (e.g. 'cat' vs 'category')
            existing_tags = [
                t for t in retrieved["metadatas"][0].get("tags", "").split(",") if t
            ]
            if new_tag in existing_tags:
                return "Tag already exists"

            existing_tags.append(new_tag)
            retrieved["metadatas"][0]["tags"] = ",".join(existing_tags)
            collection.update(
                ids=[request.form["id"]], metadatas=retrieved["metadatas"]
            )
            return "Tag added"
        except Exception as e:
            app.logger.error(e)
            return "Failure adding tag"

    @app.route("/deletetag", methods=["POST"])
    def deletetag():
        try:
            # deletes a tag in chromadb
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer", embedding_function=embedding_function
            )

            retrieved = collection.get(ids=[request.form["id"]], include=["metadatas"])
            if not retrieved["ids"]:
                return "Image not found"

            # remove the tag as a discrete token; a plain str.replace() would
            # also destroy substrings of other tags (e.g. 'cat' in 'category')
            # and left malformed commas behind
            tag_to_delete = request.form["tag"]
            existing_tags = [
                t for t in retrieved["metadatas"][0].get("tags", "").split(",") if t
            ]
            if tag_to_delete not in existing_tags:
                return "Tag doesn't exist"

            retrieved["metadatas"][0]["tags"] = ",".join(
                t for t in existing_tags if t != tag_to_delete
            )
            collection.update(
                ids=[request.form["id"]], metadatas=retrieved["metadatas"]
            )
            # force HTTPS overwise it defaults to HTTP
            return redirect(
                url_for(
                    "favorite",
                    favorite=request.form["id"],
                    _scheme="https",
                    _external=True,
                )
            )
        except Exception as e:
            app.logger.error(e)
            return "Failure removing tag"

    @app.route("/similar")
    def similar():
        try:
            # finds images that are similar to a provided image
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=ImageLoader(),
            )

            if not is_static_image(request.args.get("similar")):
                return "Bad path"
            query_image = np.array(Image.open(request.args.get("similar")))

            # https://docs.trychroma.com/usage-guide#querying-a-collection
            retrieved = collection.query(
                query_images=[query_image], include=["metadatas", "uris"], n_results=8
            )

            return render_template(
                "results.html",
                ids=retrieved["ids"][0],
                imageuris=retrieved["uris"][0],
                metadatas=retrieved["metadatas"][0],
            )
        except Exception as e:
            app.logger.error(e)
            return "Failure finding similar images"

    @app.route("/randomimages")
    def randomimages():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            
            data_loader = ImageLoader()
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=data_loader,
            )

            image_uris = []
            for img in get_imgs("/static/images/", []):
                image_uris.append(img)
            # sample() raises ValueError when the population is smaller
            # than the sample size
            randomlyselected = random.sample(image_uris, min(4, len(image_uris)))

            if not randomlyselected:
                return render_template(
                    "results.html", ids=[], imageuris=[], metadatas=[]
                )

            # https://docs.trychroma.com/usage-guide#querying-a-collection
            retrieved = collection.get(
                ids=randomlyselected, include=["metadatas", "uris"]
            )

            return render_template(
                "results.html",
                ids=retrieved["ids"],
                imageuris=retrieved["uris"],
                metadatas=retrieved["metadatas"],
            )

        except Exception as e:
            app.logger.error(e)
            return "Failure getting random images"

    @app.route("/filteredimages")
    def filteredimages():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            data_loader = ImageLoader()
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=data_loader,
            )

            # https://docs.trychroma.com/usage-guide#querying-a-collection
            # https://docs.trychroma.com/usage-guide#using-where-filters

            # whitelist the operator instead of interpolating the raw query
            # parameter straight into the where clause
            operator_map = {"gt": "$gt", "lt": "$lt", "eq": "$eq"}
            conditional = request.args.get("conditional")
            if conditional not in operator_map:
                return "Bad filter"
            try:
                value = int(request.args.get("value"))
            except (TypeError, ValueError):
                return "Bad value"

            retrieved = collection.get(
                include=["metadatas", "uris"],
                where={"favoritecount": {operator_map[conditional]: value}},
            )
            if len(retrieved["ids"]) >= 8:
                max_results = 8
            else:
                max_results = len(retrieved["ids"])
            # randomize the results
            filtered_index = random.sample(range(0, len(retrieved["ids"])), max_results)

            # TODO: order the results as well once it's implemented?
            # https://github.com/chroma-core/chroma/issues/469

            return render_template(
                "results.html",
                ids=[retrieved["ids"][i] for i in filtered_index],
                imageuris=[retrieved["uris"][i] for i in filtered_index],
                metadatas=[retrieved["metadatas"][i] for i in filtered_index],
                conditional=conditional,
                value=value,
            )

        except Exception as e:
            app.logger.error(e)
            return "Failure getting filtered images"

    @app.route("/mightlike")
    def mightlike():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            data_loader = ImageLoader()

            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=data_loader,
            )

            liked = collection.get(
                include=["embeddings", "metadatas"],
                where={"favoritecount": {"$gte": 1}},
            )

            disliked = collection.get(
                include=["embeddings", "metadatas"],
                where={"favoritecount": {"$lte": -1}},
            )

            # --- COLD START ---
            if len(liked["embeddings"]) == 0 and len(disliked["embeddings"]) == 0:
                retrieved = collection.get(
                    include=["metadatas", "uris"],
                    where={"favoritecount": {"$eq": 0}},
                    limit=8,
                )

                return render_template(
                    "results.html",
                    ids=retrieved["ids"],
                    imageuris=retrieved["uris"],
                    metadatas=retrieved["metadatas"],
                )

            # --- BUILD WEIGHTS ---
            liked_weights = [m["favoritecount"] for m in liked["metadatas"]]
            disliked_weights = [abs(m["favoritecount"]) for m in disliked["metadatas"]]

            # --- CENTROIDS ---
            liked_centroid = None
            disliked_centroid = None

            if len(liked["embeddings"]) > 0:
                liked_centroid = normalize(
                    weighted_mean(liked["embeddings"], liked_weights)
                )

            if len(disliked["embeddings"]) > 0:
                disliked_centroid = normalize(
                    weighted_mean(disliked["embeddings"], disliked_weights)
                )

            alpha = 1.5
            beta = 2.0

            # --- PREFERENCE VECTOR ---
            if liked_centroid is None:
                preference_vector = -disliked_centroid
            elif disliked_centroid is None:
                preference_vector = liked_centroid
            else:
                preference_vector = alpha * liked_centroid - beta * disliked_centroid

            noise_scale = (
                0.05  # adjust this for a small amount of randomness and variation
            )
            noise = np.random.normal(0, noise_scale, size=len(preference_vector))
            preference_vector = normalize(preference_vector + noise)

            # --- QUERY ---
            retrieved = collection.query(
                query_embeddings=[preference_vector.tolist()],
                include=["embeddings", "metadatas", "uris"],
                n_results=16,
                where={"favoritecount": {"$eq": 0}},
            )

            # --- RE-RANK ---
            results = []

            for emb, metadata, uri, id_ in zip(
                retrieved["embeddings"][0],
                retrieved["metadatas"][0],
                retrieved["uris"][0],
                retrieved["ids"][0],
            ):
                emb = normalize(emb)

                score_like = (
                    cosine_sim(emb, liked_centroid) if liked_centroid is not None else 0
                )

                score_dislike = (
                    cosine_sim(emb, disliked_centroid)
                    if disliked_centroid is not None
                    else 0
                )

                score = alpha * score_like - beta * score_dislike

                results.append(
                    {
                        "score": score,
                        "metadata": metadata,
                        "uri": uri,
                        "id": id_,
                    }
                )

            results.sort(key=lambda x: x["score"], reverse=True)

            # grab top 16, but sample that randomly down to 8 results
            candidates = results[:16]
            top = random.sample(candidates, min(8, len(candidates)))

            return render_template(
                "results.html",
                ids=[r["id"] for r in top],
                imageuris=[r["uri"] for r in top],
                metadatas=[r["metadata"] for r in top],
            )

        except Exception as e:
            app.logger.error(e)
            return "Failure getting images you might like"

    @app.route("/embedding-map")
    def embedding_map():
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
            data_loader = ImageLoader()

            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=data_loader,
            )

            all_data = collection.get(
                include=["embeddings", "metadatas", "uris"],
            )

            # if we have a substantial set of images, sample down to 1000
            num_items = len(all_data["ids"])

            if num_items > 1000:
                indices = random.sample(range(num_items), 1000)

                all_data = {
                    "ids": [all_data["ids"][i] for i in indices],
                    "embeddings": [all_data["embeddings"][i] for i in indices],
                    "metadatas": [all_data["metadatas"][i] for i in indices],
                    "uris": [all_data["uris"][i] for i in indices],
                }

            embeddings = np.array(all_data["embeddings"])

            reducer = umap.UMAP(n_components=2)
            embedding_2d = reducer.fit_transform(embeddings)

            points = []
            for i, (x, y) in enumerate(embedding_2d):
                metadata = all_data["metadatas"][i]

                if metadata["favoritecount"] > 0:
                    label = "liked"
                elif metadata["favoritecount"] < 0:
                    label = "disliked"
                else:
                    label = "neutral"

                points.append(
                    {
                        "x": float(x),
                        "y": float(y),
                        "label": label,
                        "uri": all_data["uris"][i],
                    }
                )

            return render_template("embedding-map.html", points=points)
        except Exception as e:
            app.logger.error(e)
            return "Failure generating embedding map"

    @app.route("/deleteindex")
    def deleteindex():
        # existing items don't seem to have metadata updated so in some cases it's easier just to blow it away
        try:
            client = chromadb.HttpClient(host="chromadb", port=8000)
        except Exception as e:
            app.logger.error(e)
            return "Unable to connect to ChromaDB"
        try:
            client.delete_collection(name="chromadb-photo-organizer")
        except Exception as e:
            app.logger.warning(e)
            return "Index does not exist to delete"

        return render_template("index.html", textmessage="Index deleted")

    @app.route("/duplicates")
    def duplicates():
        try:
            duplicate_results = subprocess.run(
                "fdupes -r -q -S /static/images/", capture_output=True, shell=True
            )
            if duplicate_results.returncode != 0:
                raise Exception("Fdupes return code failed")
            duplicate_results_list = duplicate_results.stdout.decode("utf-8").split(
                "\n"
            )
        except Exception as e:
            app.logger.error(e)
            return "Error checking for duplicate files"

        return render_template(
            "duplicates.html", duplicate_results=duplicate_results_list
        )

    @app.route("/favorite")
    def favorite():
        try:
            # basic defensive check against path traversal
            for arg in ["upvote", "downvote", "favorite"]:
                if request.args.get(arg) and not is_static_image(request.args.get(arg)):
                    return "Bad path"

            # favorite images and see other images that are similar to it
            client = chromadb.HttpClient(host="chromadb", port=8000)
            collection = client.get_or_create_collection(
                name="chromadb-photo-organizer",
                embedding_function=embedding_function,
                data_loader=ImageLoader(),
            )

            # upvote or downvote if needed
            for t in ["downvote", "upvote"]:
                if request.args.get(t):
                    retrieved = collection.get(
                        ids=[request.args.get(t)], include=["metadatas"]
                    )
                    if not retrieved["ids"]:
                        return "Image not found"
                    if t == "downvote":
                        retrieved["metadatas"][0]["favoritecount"] = (
                            retrieved["metadatas"][0]["favoritecount"] - 1
                        )
                    elif t == "upvote":
                        retrieved["metadatas"][0]["favoritecount"] = (
                            retrieved["metadatas"][0]["favoritecount"] + 1
                        )
                    collection.update(
                        ids=[request.args.get(t)], metadatas=retrieved["metadatas"]
                    )

            # figure out which image to load up
            if request.args.get("favorite"):
                img = request.args.get("favorite")
            elif request.args.get("upvote"):
                # get a similar image
                query_image = np.array(Image.open(request.args.get("upvote")))
                # return a few images since the first image is always the one searched for
                # we also don't want to get into a loop where the images are all completely
                # similar to one another so we pick one at random
                retrieved = collection.query(
                    query_images=[query_image], include=["metadatas"], n_results=6
                )
                similar_ids = retrieved["ids"][0]
                # randint(1, 5) would IndexError on small result sets; skip the
                # first result (the searched-for image) only when there is one
                img = (
                    random.choice(similar_ids[1:])
                    if len(similar_ids) > 1
                    else similar_ids[0]
                )
            else:
                # randomly select an image if nothing is passed in or we downvoted an image
                image_uris = []
                for img in get_imgs("/static/images/", []):
                    image_uris.append(img)
                if not image_uris:
                    return "No images available"
                img = random.choice(image_uris)

            retrieved = collection.get(ids=[img], include=["metadatas", "uris"])
            if not retrieved["ids"]:
                return "Image not found"

            # get image EXIF metadata if it exists
            img_exif = {}
            try:
                with Image.open(retrieved["ids"][0]) as img_file:
                    exif = img_file.getexif()
                    for tag_id in exif:
                        tag = TAGS.get(tag_id, tag_id)
                        img_exif[tag] = exif.get(tag_id)
            except (OSError, ValueError):
                pass
            if not img_exif:
                img_exif = None

            # reorder metadata dictionary (.get with a default keeps older
            # items that lack caption/tags from raising KeyError, and the
            # templates expect strings rather than None)
            desired_order_list = ["favoritecount", "caption", "tags", "relative_path"]
            reordered_dict = {
                k: retrieved["metadatas"][0].get(k, "") for k in desired_order_list
            }
            retrieved["metadatas"][0] = reordered_dict

            return render_template(
                "favorite.html",
                id=retrieved["ids"][0],
                imageuris=retrieved["uris"],
                metadatas=retrieved["metadatas"],
                exif=img_exif,
            )
        except Exception as e:
            app.logger.error(e)
            return "Failure in favorite images"

    return app
