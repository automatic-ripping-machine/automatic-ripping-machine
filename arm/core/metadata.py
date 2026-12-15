"""Main file for interacting with omdb and tmdb"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

import requests

import arm.config.config as cfg

logger = logging.getLogger(__name__)

TMDB_YEAR_REGEX = r"-\d{0,2}-\d{0,2}"
# Seconds before an OMDb/TMDB request is abandoned; identification continues without it.
REQUEST_TIMEOUT = 30


def call_omdb_api(title=None, year=None, imdb_id=None, plot="short"):
    """
    Queries OMDbapi.org for title information and parses if it's a movie
        or a tv series
    :param title: Title of job
    :param year: year if supplied
    :param imdb_id: imdb if supplied
    :param plot: if plot should be short/full. Defaults "short"
    :return: dict of
    """
    omdb_api_key = cfg.arm_config.get('OMDB_API_KEY') or ""
    if not omdb_api_key:
        logger.debug("OMDB_API_KEY is empty; skipping OMDb lookup")
        return None
    title_info = None
    # Default url
    str_url = f"https://www.omdbapi.com/?s={title}&plot={plot}&r=json&apikey={omdb_api_key}"
    # Build url for omdb
    if imdb_id:
        quoted_id = urllib.parse.quote(str(imdb_id))
        str_url = f"https://www.omdbapi.com/?i={quoted_id}&plot={plot}&r=json&apikey={omdb_api_key}"
    elif title:
        # try:
        title = urllib.parse.quote(title)
        if year and year is not None:
            year = urllib.parse.quote(year)
            str_url = f"https://www.omdbapi.com/?s={title}&y={year}&plot={plot}&r=json&apikey={omdb_api_key}"
        else:
            str_url = f"https://www.omdbapi.com/?s={title}&plot={plot}&r=json&apikey={omdb_api_key}"
    else:
        logger.debug("no params")
        return None
    # connect to omdb and add background key
    try:
        title_info_json = urllib.request.urlopen(str_url, timeout=REQUEST_TIMEOUT).read()
        title_info = json.loads(title_info_json.decode())
        title_info['background_url'] = None
        logger.debug(f"omdb - {title_info}")
        if 'Error' in title_info or title_info['Response'] == "False":
            title_info = None
    except (OSError, json.JSONDecodeError) as error:
        logger.warning(f"omdb call failed with error - {_redact_key(error, omdb_api_key)}")
        title_info = None
    else:
        logger.debug("omdb - call was successful")
    return title_info


def _redact_key(error: object, secret: str) -> str:
    """Redact API keys from exception strings before logging."""
    msg = str(error)
    return msg.replace(secret, "<redacted>") if secret else msg


def get_omdb_poster(title=None, year=None, imdb_id=None, plot="short"):
    """
    Queries OMDbapi.org for the poster for movie/show
    :param title: title of movie/show
    :param year: year of release
    :param imdb_id: imdb id of movie/show
    :param plot: short or full plot
    :return: [poster_link, imdb_id]
    """
    omdb_api_key = cfg.arm_config.get('OMDB_API_KEY') or ""
    if not omdb_api_key:
        return None, None
    if imdb_id:
        q_imdb = urllib.parse.quote(str(imdb_id), safe="")
        str_url = f"https://www.omdbapi.com/?i={q_imdb}&plot={plot}&r=json&apikey={omdb_api_key}"
        str_url_2 = ""
    elif title:
        q_title = urllib.parse.quote(str(title))
        q_year = urllib.parse.quote(str(year or ""))
        str_url = f"https://www.omdbapi.com/?s={q_title}&y={q_year}&plot={plot}&r=json&apikey={omdb_api_key}"
        str_url_2 = f"https://www.omdbapi.com/?t={q_title}&y={q_year}&plot={plot}&r=json&apikey={omdb_api_key}"
    else:
        logger.debug("no params")
        return None, None
    try:
        title_info_json = urllib.request.urlopen(str_url, timeout=REQUEST_TIMEOUT).read()
    except Exception as error:
        logger.debug(f"Failed to reach OMdb - {_redact_key(error, omdb_api_key)}")
    else:
        title_info = json.loads(title_info_json.decode())
        # logger.debug("omdb - " + str(title_info))
        if 'Error' not in title_info:
            return title_info['Search'][0]['Poster'], title_info['Search'][0]['imdbID']

        try:
            title_info_json2 = urllib.request.urlopen(requests.utils.requote_uri(str_url_2),
                                                      timeout=REQUEST_TIMEOUT).read()
            title_info2 = json.loads(title_info_json2.decode())
            # logger.debug("omdb - " + str(title_info2))
            if 'Error' not in title_info2:
                return title_info2['Poster'], title_info2['imdbID']
        except Exception as error:
            logger.warning(f"Failed to reach OMdb - {_redact_key(error, omdb_api_key)}")

    return None, None


def get_tmdb_poster(search_query=None, year=None):
    """
    Queries api.themoviedb.org for the poster and backdrop for movie
    :param search_query: title of movie/show
    :param year: year of movie/show
    :return: dict of search results
    """
    tmdb_api_key = cfg.arm_config.get('TMDB_API_KEY') or ""
    search_results, poster_base, response = tmdb_fetch_results(search_query, year, tmdb_api_key)

    # if status_code is in search_results we know there was an error
    if 'status_code' in search_results:
        logger.debug("get_tmdb_poster failed with TMDB error response")
        return None

    # If movies are found return those after processing
    if search_results.get('total_results', 0) > 0:
        return tmdb_process_poster(search_results, poster_base)

    if not tmdb_api_key:
        return None

    # Search tmdb for tv series
    url = (
        f"https://api.themoviedb.org/3/search/tv?api_key={tmdb_api_key}"
        f"&query={urllib.parse.quote(str(search_query or ''))}"
    )
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        search_results = json.loads(response.text)
    except (requests.RequestException, ValueError) as err:
        logger.debug(f"get_tmdb_poster tv search failed: {_redact_key(err, tmdb_api_key)}")
        return None
    if search_results.get('total_results', 0) > 0:
        return tmdb_process_poster(search_results, poster_base)
    logger.debug("No results found")
    return None


def tmdb_process_poster(search_results, poster_base):
    """
    Process the results from tmdb and fix results with poster\n
    :param search_results: results from tmdb search
    :param poster_base: poster_base from search
    :return: Single media entry with poster or None if none found
    """
    for media in search_results['results']:
        if media['poster_path'] is not None and 'release_date' in media:
            media['poster_url'] = f"{poster_base}{media['poster_path']}"
            media["Plot"] = media['overview']
            media['background_url'] = f"{poster_base}{media['backdrop_path']}"
            media['Type'] = "movie"
            return media
    return None


def tmdb_search(search_query=None, year=None):
    """
    Queries api.themoviedb.org for movies close to the query
    :param search_query: title of movie or tv show
    :param year: year of release
    :return: json/dict of search results
    """
    tmdb_api_key = cfg.arm_config.get('TMDB_API_KEY') or ""
    search_results, poster_base, response = tmdb_fetch_results(search_query, year, tmdb_api_key)
    if 'status_code' in search_results:
        logger.error("tmdb_fetch_results returned TMDB error response")
        return None
    return_results = {}
    if search_results.get('total_results', 0) > 0:
        return tmdb_process_results(poster_base, return_results, search_results, "movie")
    if not tmdb_api_key:
        return None
    # Search for tv series
    logger.debug("tmdb_search - movie not found, trying tv series ")
    url = (
        f"https://api.themoviedb.org/3/search/tv?api_key={tmdb_api_key}"
        f"&query={urllib.parse.quote(str(search_query or ''))}"
    )
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        search_results = json.loads(response.text)
    except (requests.RequestException, ValueError) as err:
        logger.debug(f"tmdb_search tv failed: {_redact_key(err, tmdb_api_key)}")
        return None
    if search_results.get('total_results', 0) > 0:
        return tmdb_process_results(poster_base, return_results, search_results, "series")

    # We got to here with no results give nothing back
    logger.debug("tmdb_search - no results found")
    return None


def tmdb_process_results(poster_base, return_results, search_results, media_type="movie"):
    """
    Process search result so that it follows omdb style of output
    :param poster_base: Base path to the poster
    :param return_results: dict of results to be returned in omdb format
    :param search_results: results from tmdb
    :param media_type: movie or series
    :return: dict/json that will be returned to arm
    """
    for result in search_results['results']:
        result['poster_path'] = result['poster_path'] if result['poster_path'] is not None else None
        result['release_date'] = '0000-00-00' if 'release_date' not in result else result['release_date']
        result['imdbID'] = tmdb_get_imdb(result['id'])
        result['Year'] = re.sub(TMDB_YEAR_REGEX, "", result['first_air_date']) if 'first_air_date' in result else \
            re.sub(TMDB_YEAR_REGEX, "", result['release_date'])
        result['Title'] = result['title'] if 'title' in result else result['name']  # This isn't great
        result['Type'] = media_type
        result['Poster'] = f"{poster_base}{result['poster_path']}"
        result['background_url'] = f"{poster_base}{result['backdrop_path']}"
        result["Plot"] = result['overview']
    return_results['Search'] = search_results['results']
    return return_results


def tmdb_get_imdb(tmdb_id):
    """
    Queries api.themoviedb.org for imdb_id by TMDB id\n
    :param tmdb_id: tmdb id of media
    :return: str of imdb_id
    """
    # https://api.themoviedb.org/3/movie/78?api_key=
    # &append_to_response=alternative_titles,changes,credits,images,keywords,lists,releases,reviews,similar,videos
    tmdb_api_key = cfg.arm_config.get('TMDB_API_KEY') or ""
    if not tmdb_api_key:
        return None
    url = (
        f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={tmdb_api_key}&"
        "append_to_response=alternative_titles,credits,images,keywords,releases,reviews,similar,videos,external_ids"
    )
    url_tv = f"https://api.themoviedb.org/3/tv/{tmdb_id}/external_ids?api_key={tmdb_api_key}"
    # Making a get request
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        search_results = json.loads(response.text)
        # 'status_code' means id wasn't found
        if 'status_code' in search_results:
            # Try tv series
            response = requests.get(url_tv, timeout=REQUEST_TIMEOUT)
            tv_json = json.loads(response.text)
            if 'status_code' not in tv_json:
                return tv_json['imdb_id']
            return None
        return search_results['external_ids']['imdb_id']
    except (requests.RequestException, ValueError, KeyError) as err:
        logger.debug(f"tmdb_get_imdb failed: {_redact_key(err, tmdb_api_key)}")
        return None


def tmdb_find(imdb_id):
    """
    basic function to return an object from TMDB from only the IMDB id
    :param str imdb_id: the IMDB id to lookup
    :return: dict in the standard 'arm' format
    """
    tmdb_api_key = cfg.arm_config.get('TMDB_API_KEY') or ""
    if not tmdb_api_key:
        return None
    # The id comes from the job/web form; keep it a single path segment of the /find/ endpoint
    find_id = urllib.parse.quote(str(imdb_id), safe="")
    url = f"https://api.themoviedb.org/3/find/{find_id}?api_key={tmdb_api_key}&external_source=imdb_id"
    poster_size = "original"
    poster_base = f"https://image.tmdb.org/t/p/{poster_size}"
    # Making a get request
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        search_results = json.loads(response.text)
    except (requests.RequestException, ValueError) as err:
        logger.debug(f"tmdb_find failed: {_redact_key(err, tmdb_api_key)}")
        return None
    # logger.debug(f"tmdb_find = {search_results}")
    movie_results = search_results.get('movie_results') or []
    tv_results = search_results.get('tv_results') or []
    if movie_results:
        # We want to push out everything even if we don't use it right now, it may be used later.
        return_results = {'results': movie_results}
        return_results['poster_url'] = f"{poster_base}{return_results['results'][0].get('poster_path')}"
        return_results["Plot"] = return_results['results'][0].get('overview', '')
        return_results['background_url'] = f"{poster_base}{return_results['results'][0].get('backdrop_path')}"
        return_results['Type'] = "movie"
        return_results['imdbID'] = imdb_id
        return_results['Poster'] = return_results['poster_url']
        return_results['Year'] = re.sub(TMDB_YEAR_REGEX, "", return_results['results'][0].get('release_date', ''))
        return_results['Title'] = return_results['results'][0].get('title', '')
    elif tv_results:
        # We want to push out everything even if we don't use it right now, it may be used later.
        return_results = {'results': tv_results}
        return_results['poster_url'] = f"{poster_base}{return_results['results'][0].get('poster_path')}"
        return_results["Plot"] = return_results['results'][0].get('overview', '')
        return_results['background_url'] = f"{poster_base}{return_results['results'][0].get('backdrop_path')}"
        return_results['imdbID'] = imdb_id
        return_results['Type'] = "series"
        return_results['Poster'] = return_results['poster_url']
        return_results['Year'] = re.sub(TMDB_YEAR_REGEX, "", return_results['results'][0].get('first_air_date', ''))
        return_results['Title'] = return_results['results'][0].get('name', '')
    else:
        return None
    return return_results


def validate_imdb(imdb_id):
    """
    Validate that the imdb id we got
    :param str imdb_id:
    :return:
    """
    # ['tt', 'nm', 'co', 'ev', 'ch' or 'ni'] - 123456789
    # /ev\d{7}\/\d{4}(-\d)?|(ch|co|ev|nm|tt)\d{7}/
    # /^ev\d{7}\/\d{4}(-\d)?$|^(ch|co|ev|nm|tt)\d{7}$/
    logger.debug(imdb_id)


def tmdb_fetch_results(search_query, year, tmdb_api_key):
    """
    Main function for fetching movie results from TMDB\n
    :param str search_query: search query from ARMui
    :param str year: the year of the movie/tv-show
    :param str tmdb_api_key: tmdb API key
    :return: [search_results dict, poster_img string, requests Response]
    """
    # https://api.themoviedb.org/3/movie/78?api_key= # base url
    # Additional
    # &append_to_response=alternative_titles,changes,credits,images,keywords,lists,releases,reviews,similar,videos
    tmdb_api_key = tmdb_api_key or cfg.arm_config.get('TMDB_API_KEY') or ""
    if not tmdb_api_key:
        return {}, "https://image.tmdb.org/t/p/original", None
    encoded_query = urllib.parse.quote(str(search_query or ""))
    if year:
        url = (
            f"https://api.themoviedb.org/3/search/movie?api_key={tmdb_api_key}"
            f"&query={encoded_query}&year={urllib.parse.quote(str(year))}"
        )
    else:
        url = f"https://api.themoviedb.org/3/search/movie?api_key={tmdb_api_key}&query={encoded_query}"
    # Valid poster sizes
    # "w92", "w154", "w185", "w342", "w500", "w780", "original"
    poster_size = "original"
    poster_base = f"https://image.tmdb.org/t/p/{poster_size}"
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        return_json = json.loads(response.text)
    except (requests.RequestException, ValueError) as err:
        logger.debug(f"_tmdb_fetch_search_results failed: {_redact_key(err, tmdb_api_key)}")
        return {}, poster_base, None
    return return_json, poster_base, response
